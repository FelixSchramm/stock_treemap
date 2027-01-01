/**
 * Protected Claude value-analysis JSON import view (`#/import`, #549).
 *
 * Independent of the ad-hoc worker. Never writes on preview or GET, never persists raw files or
 * preview tokens in browser storage or the URL, never displays raw JSON and never echoes private text
 * from invalid files.
 */
import { postRaw } from "./api.js";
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
  formatIsoDe,
  localStatusView,
  metricsTable,
  replicaStatusView,
  reportDetailHref,
  scenariosSection,
  sourcesList,
  statementList,
  statusList,
  watchlistStatusView,
} from "./report-status.js";
import { note } from "./view.js";

const PREVIEW_PATH = "/api/reports/import/preview";
const CONFIRM_PATH = "/api/reports/import/confirm";
const MAX_IMPORT_BYTES = 256 * 1024;
const TOO_LARGE_MESSAGE = "Die Datei überschreitet die maximale Größe von 256 KiB.";
const EMPTY_FILE_MESSAGE = "Die ausgewählte Datei ist leer.";
const NO_FILE_MESSAGE = "Bitte zuerst eine JSON-Exportdatei auswählen.";
const READ_ERROR_MESSAGE = "Die Datei konnte nicht als UTF-8-Text gelesen werden.";
const PRIVATE_VISIBILITY_NOTICE = (
  "Gespeicherte Zusammenfassungen sind für vorhandene Geräte im privaten Netz lesbar. "
  + "Die Rohdatei verbleibt nur bis zur Bestätigung oder zum Abbruch im Arbeitsspeicher "
  + "und wird nicht im Browser-Speicher oder in der URL abgelegt."
);

const EFFECT_BADGES = {
  enqueue_membership_intent: { key: "pending", label: "Neuer Bericht + Watchlist-Auftrag" },
  unchanged_replay: { key: "present", label: "Identischer Wiederholungslauf" },
  conflict: { key: "review", label: "Konflikt – Speicherung gesperrt" },
};
const CONFLICT_ACTIONS = new Set(["conflict", "deleted_replay"]);

// Ephemeral in-memory draft state only; cleared on cancel, success and sign-out.
let rawText = null;
let selectedFileName = null;
let preview = null;
let confirmedResult = null;
let feedback = null;
let fieldErrors = [];
let busyMode = null; // null | "preview" | "confirm"
let confirmChecked = false;
let clearEpoch = 0;

/** Discard every piece of ephemeral import state from memory. */
export function clearImportState() {
  clearEpoch += 1;
  rawText = null;
  selectedFileName = null;
  preview = null;
  confirmedResult = null;
  feedback = null;
  fieldErrors = [];
  busyMode = null;
  confirmChecked = false;
}

onPrivateClear(clearImportState);

/** Measure exact UTF-8 byte length without retaining copies. */
function utf8ByteLength(text) {
  return new TextEncoder().encode(text).byteLength;
}

/** Extract safe structured error lines from a server response without echoing raw values. */
function extractFieldErrors(error) {
  const list = error?.body?.errors;
  if (!Array.isArray(list)) return [];
  return list
    .filter((item) => item && typeof item.message === "string" && item.message.trim())
    .map((item) => {
      const field = typeof item.field === "string" && item.field.trim() ? `${item.field}: ` : "";
      return `${field}${item.message}`;
    });
}

/** Format a human-readable listing line from the preview payload. */
function listingLine(listing) {
  const parts = [
    listing.symbol,
    listing.venue,
    listing.currency,
    listing.isin ? `ISIN ${listing.isin}` : null,
    listing.share_form ? `Form: ${listing.share_form}` : null,
  ].filter(Boolean);
  return parts.join(" · ");
}

/** Render the preview section for human verification before explicit confirmation. */
function previewSection(data, handlers) {
  const effect = data.watchlist_effect ?? {};
  const isDeletedReplay = effect.action === "deleted_replay";
  const isConflict = CONFLICT_ACTIONS.has(effect.action);
  const badgeAction = isConflict ? "conflict" : effect.action;
  const badgeInfo = Object.hasOwn(EFFECT_BADGES, badgeAction)
    ? EFFECT_BADGES[badgeAction]
    : { key: "pending", label: "Prüfung erforderlich" };
  const detailHref = reportDetailHref(effect.existing_report_id);

  const confirmBox = el("input", {
    id: "import-confirm-check",
    type: "checkbox",
    checked: confirmChecked,
    disabled: Boolean(busyMode) || isConflict,
  });
  const confirmButton = el(
    "button",
    {
      type: "button",
      class: "action",
      disabled: Boolean(busyMode) || isConflict || !confirmChecked,
      onclick: () => handlers.onConfirm(),
    },
    busyMode === "confirm" ? "Speicherung läuft …" : "Import bestätigen und speichern",
  );
  confirmBox.addEventListener("change", (event) => {
    const checked = Boolean(event.target.checked);
    handlers.onToggleConfirm(checked);
    confirmButton.disabled = Boolean(busyMode) || isConflict || !checked;
  });
  const cancelButton = el(
    "button",
    {
      type: "button",
      class: "action",
      disabled: Boolean(busyMode),
      onclick: () => handlers.onCancel(),
    },
    "Abbrechen",
  );

  return el(
    "section",
    { class: "position import-preview", "aria-label": "Importvorschau" },
    el("h2", null, "Vorschau der externen Analyse"),
    el(
      "p",
      { class: "notice" },
      "Externe Analyse (von Ihnen bereitgestellt). Diese Vorschau erstellt noch keinen Bericht und keine Watchlist-Aktion.",
    ),
    el(
      "dl",
      { class: "report-meta" },
      el("dt", null, "Unternehmen"),
      el("dd", null, data.name || data.listing?.name || "n. v."),
      el("dt", null, "Listing"),
      el("dd", null, listingLine(data.listing ?? {}) || "n. v."),
      !isDeletedReplay && el("dt", null, "Identitätsstatus"),
      !isDeletedReplay && el("dd", null, effect.identity_status === "verified" ? "Geprüft" : "Vorläufig (ungeprüft)"),
      el("dt", null, "Abgeschlossen am"),
      el("dd", null, formatIsoDe(data.completed_at)),
      el("dt", null, "Datenstand"),
      el("dd", null, formatIsoDe(data.as_of)),
      el("dt", null, "Herkunft"),
      el("dd", null, data.origin_label || "Claude-Import (extern)"),
      el("dt", null, "Vorschau gültig bis"),
      el("dd", null, formatIsoDe(data.expires_at)),
    ),
    el(
      "div",
      { class: "position import-effect" },
      el("h3", null, "Beabsichtigte Wirkung"),
      el("p", null, el("span", { class: "badge", "data-state": badgeInfo.key }, badgeInfo.label)),
      effect.note && el("p", null, effect.note),
      detailHref && el("p", null, el("a", { href: detailHref }, "Vorhandenen Bericht öffnen")),
    ),
    el("h3", null, "Zusammenfassung"),
    statementList(data.summary),
    el("h3", null, "Chancen"),
    statementList(data.opportunities),
    el("h3", null, "Risiken"),
    statementList(data.risks),
    el("h3", null, "Kennzahlen"),
    metricsTable(data.metrics),
    el("h3", null, "DCF-Ergebnisse"),
    scenariosSection(data.scenarios, data.dcf_origin),
    el("h3", null, "Quellen"),
    sourcesList(data.sources),
    el(
      "div",
      { class: "position import-confirm-area" },
      note(PRIVATE_VISIBILITY_NOTICE),
      !isConflict && el(
        "label",
        { class: "switch" },
        confirmBox,
        "Ich bestätige diese externe Analyse und möchte sie dauerhaft im privaten Berichtsarchiv speichern.",
      ),
      isConflict && el(
        "p",
        { class: "field-error", role: "alert" },
        isDeletedReplay
          ? "Bitte wählen Sie einen Export für einen anderen Lauf oder brechen Sie ab."
          : "Zu dieser Lauf-ID existiert bereits ein Bericht mit abweichendem Inhalt. Bitte Datei korrigieren oder abbrechen.",
      ),
      el("div", { class: "report-actions" }, confirmButton, cancelButton),
    ),
  );
}

/** Render the server-confirmed save result with independent local, R2 and Watchlist statuses. */
function resultSection(result, onReset) {
  const detailHref = reportDetailHref(result.report_id);
  const heading = result.created ? "Bericht gespeichert" : "Bericht gespeichert (bereits vorhanden)";
  const summaryNote = result.created
    ? "Der Bericht wurde als Claude-Import gespeichert. R2-Abgleich und Watchlist-Auftrag laufen getrennt."
    : "Dieser identische Import war bereits gespeichert; es wurde kein zweiter Bericht und keine weitere Aktion angelegt.";
  return el(
    "section",
    { class: "position import-result", role: "status" },
    el("h2", null, heading),
    el("p", { class: "notice" }, summaryNote),
    statusList([
      localStatusView({ status: "saved", label: "Lokal gespeichert", archived_at: result.archived_at }),
      replicaStatusView(result.replica_op),
      watchlistStatusView(result.watchlist_intent),
    ]),
    el(
      "div",
      { class: "report-actions" },
      detailHref && el("a", { class: "action", href: detailHref }, "Bericht öffnen"),
      el("button", { type: "button", class: "action", onclick: onReset }, "Weiteren Bericht importieren"),
    ),
  );
}

/**
 * Build the Claude JSON import view.
 *
 * @param {?{href: string, name: string}} origin Previous route for the back link.
 * @returns {Element} View element that reacts to session updates and cleans up on sign-out.
 */
export function importView(origin = null) {
  const container = el("section", { class: "depot report-import" });
  const fileInputNode = el("input", {
    id: "import-file",
    type: "file",
    accept: ".json,application/json",
    onchange: () => {
      if (preview || confirmedResult || fieldErrors.length || feedback?.isError) {
        rawText = null;
        selectedFileName = null;
        preview = null;
        confirmChecked = false;
        fieldErrors = [];
        feedback = null;
        draw();
      }
    },
  });
  let unsubscribeSession = null;
  let seenConnected = false;

  /** Stop listening once this view has been attached and later removed from the DOM. */
  function active() {
    if (container.isConnected) {
      seenConnected = true;
      return true;
    }
    if (!seenConnected) return true;
    unsubscribeSession?.();
    unsubscribeSession = null;
    return false;
  }

  /** Reset preview and input file cleanly without persisting anything. */
  function cancelPreview(message = "Vorschau verworfen. Es wurde nichts gespeichert.") {
    if (busyMode) return;
    rawText = null;
    selectedFileName = null;
    preview = null;
    confirmChecked = false;
    fieldErrors = [];
    feedback = { text: message, isError: false };
    if (fileInputNode) fileInputNode.value = "";
    draw();
  }

  /** Read and validate the selected local file without writing anything on the server. */
  async function handlePreview(event) {
    event.preventDefault();
    if (busyMode) return;
    const file = fileInputNode?.files?.[0] ?? null;
    fieldErrors = [];
    confirmedResult = null;
    preview = null;
    confirmChecked = false;
    rawText = null;
    if (!file) {
      feedback = { text: NO_FILE_MESSAGE, isError: true };
      draw();
      return;
    }
    if (file.size === 0) {
      feedback = { text: EMPTY_FILE_MESSAGE, isError: true };
      draw();
      return;
    }
    if (file.size > MAX_IMPORT_BYTES) {
      feedback = { text: TOO_LARGE_MESSAGE, isError: true };
      draw();
      return;
    }
    busyMode = "preview";
    feedback = { text: "Datei wird geprüft …", isError: false };
    draw();
    let text;
    try {
      text = await file.text();
    } catch {
      busyMode = null;
      feedback = { text: READ_ERROR_MESSAGE, isError: true };
      draw();
      return;
    }
    if (!text.trim()) {
      busyMode = null;
      feedback = { text: EMPTY_FILE_MESSAGE, isError: true };
      draw();
      return;
    }
    if (utf8ByteLength(text) > MAX_IMPORT_BYTES) {
      busyMode = null;
      feedback = { text: TOO_LARGE_MESSAGE, isError: true };
      draw();
      return;
    }
    const epoch = clearEpoch;
    try {
      const answer = await postRaw(PREVIEW_PATH, text, "application/json", reportWriteHeaders());
      if (epoch !== clearEpoch) return;
      rawText = text;
      selectedFileName = file.name || "export.json";
      preview = answer;
      feedback = null;
    } catch (error) {
      if (epoch !== clearEpoch) return;
      rawText = null;
      selectedFileName = null;
      preview = null;
      fieldErrors = extractFieldErrors(error);
      feedback = { text: error.message || "Ungültiges Berichtsformat.", isError: true };
      if (error.status === 401 || error.status === 403) loadReportSession({ force: true });
    } finally {
      if (epoch === clearEpoch) busyMode = null;
    }
    if (epoch === clearEpoch && active()) draw();
  }

  /** Submit the exact previewed report after explicit owner confirmation. */
  async function handleConfirm() {
    if (busyMode || !preview || !rawText || !confirmChecked) return;
    if (CONFLICT_ACTIONS.has(preview.watchlist_effect?.action)) return;
    const envelope = (
      `{"preview_token":${JSON.stringify(preview.preview_token)},"confirmed":true,"report":${rawText.trim()}}`
    );
    if (utf8ByteLength(envelope) > MAX_IMPORT_BYTES) {
      feedback = { text: TOO_LARGE_MESSAGE, isError: true };
      draw();
      return;
    }
    busyMode = "confirm";
    fieldErrors = [];
    feedback = { text: "Bericht wird gespeichert …", isError: false };
    draw();
    const epoch = clearEpoch;
    try {
      const answer = await postRaw(CONFIRM_PATH, envelope, "application/json", reportWriteHeaders());
      if (epoch !== clearEpoch) return;
      // Discard raw file content and preview token immediately after server confirmation.
      rawText = null;
      selectedFileName = null;
      preview = null;
      confirmChecked = false;
      confirmedResult = answer;
      feedback = null;
      if (fileInputNode) fileInputNode.value = "";
    } catch (error) {
      if (epoch !== clearEpoch) return;
      fieldErrors = extractFieldErrors(error);
      feedback = { text: error.message || "Import konnte nicht gespeichert werden.", isError: true };
      if (error.status === 401 || error.status === 403) loadReportSession({ force: true });
    } finally {
      if (epoch === clearEpoch) busyMode = null;
    }
    if (epoch === clearEpoch && active()) draw();
  }

  /** Build the access gate message or the interactive file-selection form. */
  function buildContent() {
    const session = getReportSession();
    if (!session.loaded) return note("Anmeldestatus wird geprüft …");
    if (!session.enabled) {
      return el(
        "p",
        { class: "notice" },
        "Der Claude-Import ist derzeit nicht aktiviert. Im Demo-Modus oder bei deaktiviertem Berichtsarchiv werden keine Berichte gespeichert.",
      );
    }
    if (session.error) {
      return el(
        "div",
        { class: "position" },
        el("p", { class: "notice" }, `Anmeldestatus derzeit nicht verfügbar: ${session.error}`),
        el("button", {
          type: "button",
          class: "action",
          onclick: () => loadReportSession({ force: true }),
        }, "Status erneut prüfen"),
      );
    }
    if (!session.authConfigured) {
      return el(
        "p",
        { class: "notice" },
        "Schreibzugriffe sind gesperrt: Die Besitzeranmeldung ist nicht eingerichtet. Vorhandene Berichte und PDFs bleiben lesbar.",
      );
    }
    if (!session.owner) {
      fileInputNode.value = "";
      return el(
        "div",
        { class: "position" },
        el(
          "p",
          { class: "notice" },
          "Nur Lesezugriff: Zum Importieren einer Claude-Analyse bitte als Besitzer anmelden. Vorhandene Berichte und PDFs bleiben ohne Anmeldung lesbar.",
        ),
        el("div", { class: "report-actions" }, el("a", { class: "action", href: LOGIN_PATH }, "Anmelden")),
      );
    }
    if (!session.writerEnabled) {
      return el(
        "p",
        { class: "notice" },
        "Schreibzugriffe auf Berichte sind derzeit deaktiviert. Vorhandene Berichte und PDFs bleiben lesbar.",
      );
    }

    if (confirmedResult) {
      return resultSection(confirmedResult, () => {
        confirmedResult = null;
        feedback = null;
        fieldErrors = [];
        draw();
      });
    }

    fileInputNode.disabled = Boolean(busyMode);

    const form = el(
      "form",
      { class: "position import-form", onsubmit: handlePreview },
      el(
        "p",
        { class: "notice" },
        "Externe Claude-Wertanalyse (Schema v1, JSON bis 256 KiB). Dieser Import arbeitet unabhängig vom Ad-hoc-Worker und verbraucht kein Modellkontingent.",
      ),
      note(PRIVATE_VISIBILITY_NOTICE),
      el(
        "div",
        { class: "field" },
        el("label", { for: "import-file" }, "Exportdatei (JSON)"),
        fileInputNode,
        selectedFileName && note(`Geprüfte Datei: ${selectedFileName}`),
      ),
      el(
        "div",
        { class: "report-actions" },
        el(
          "button",
          { type: "submit", class: "action", disabled: Boolean(busyMode) },
          busyMode === "preview" ? "Prüfung läuft …" : "Vorschau prüfen",
        ),
        preview && el(
          "button",
          { type: "button", class: "action", disabled: Boolean(busyMode), onclick: () => cancelPreview() },
          "Auswahl verwerfen",
        ),
      ),
    );

    const feedbackNodes = [];
    if (feedback) {
      feedbackNodes.push(el(
        "p",
        {
          class: feedback.isError ? "field-error" : "note",
          role: feedback.isError ? "alert" : "status",
        },
        feedback.text,
      ));
    }
    if (fieldErrors.length) {
      feedbackNodes.push(el(
        "ul",
        { class: "facts field-error", role: "alert" },
        fieldErrors.map((line) => el("li", null, line)),
      ));
    }

    return el(
      "div",
      { class: "depot", "aria-busy": busyMode ? "true" : null },
      form,
      ...feedbackNodes,
      preview && previewSection(preview, {
        onToggleConfirm: (checked) => {
          confirmChecked = checked;
        },
        onConfirm: handleConfirm,
        onCancel: () => cancelPreview(),
      }),
    );
  }

  /** Re-render the entire import container cleanly. */
  function draw() {
    if (!active()) return;
    const back = el(
      "p",
      { class: "back" },
      el("a", { href: origin?.href ?? "#/start" }, origin ? `Zurück zu ${origin.name}` : "Zurück zu Start"),
    );
    container.replaceChildren(back, buildContent());
  }

  unsubscribeSession = onReportSessionChange(draw);
  draw();
  if (!getReportSession().loaded) loadReportSession();
  return container;
}
