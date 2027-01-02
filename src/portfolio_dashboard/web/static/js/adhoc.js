/**
 * Ad-hoc tickers of the analysis tabs (#156, #342): the ticker field, the choices of this page and the view
 * of one ticker with its dated facts, the confirmations of this session, the unsaved DCF preview and the
 * optional model assessment with the scenarios the server calculates from it.
 *
 * Everything lives in memory, so a reload forgets every choice and confirmation; nothing goes into the
 * address or into browser storage.
 */
import { api, post } from "./api.js";
import { el } from "./dom.js";
import { followRequest } from "./refresh.js";
import {
  DEFAULT_ARCHIVAL_NOTICE,
  LOGIN_PATH,
  getReportSession,
  loadReportSession,
  onPrivateClear,
  onReportSessionChange,
  reportWriteHeaders,
} from "./report-session.js";
import {
  isReportId,
  localStatusView,
  replicaStatusView,
  reportDetailHref,
  statusList,
  watchlistStatusView,
} from "./report-status.js";
import { detailTable, historySection, scenarioArea } from "./valuation-detail.js";
import { applyDrafts, draftEditor, forgetDraft, helpName } from "./valuation-editor.js";
import { dataStatus, note } from "./view.js";

const MAX_LISTINGS = 3;
const POLL_INTERVAL = 2_000;
const POLL_LIMIT = 20 * 60_000;
const TIMEOUT_MESSAGE = "Status unbekannt – später neu laden";
// A new request starts its run at once; by then the reserve timer on the Pi was due as well.
const STALL_LIMIT = 5 * 60_000;
const QUEUED_HINT = "Der Pi startet den Auftrag von selbst, meist innerhalb einer Minute.";
const STALLED_HINT = "Der Lauf auf dem Pi scheint nicht aktiv zu sein. Der Auftrag bleibt gültig.";
const FACTS_RUNNING_HINT = "Die Fakten stehen meist nach etwa einer Minute da.";
const ASSESSMENT_RUNNING_HINT = "Das Sprachmodell kann einige Minuten brauchen.";
const LIMIT_NOTE = "Höchstens fünf Einschätzungen pro Tag.";
const FACTS_NO_WRITE_NOTE = "Nur Fakten laden legt keinen Bericht und keinen Watchlist-Auftrag an.";
const ARCHIVAL_CONSEQUENCE_NOTE = (
  "Folge bei Erfolg: Bericht wird dauerhaft gespeichert (sichtbar für vorhandene Geräte im privaten Netz), "
  + "für den R2-Abgleich vorgemerkt und als Watchlist-Auftrag angelegt. "
  + FACTS_NO_WRITE_NOTE
);
const ARCHIVAL_CONFIRM_LABEL = (
  "Ich habe den Hinweis zur dauerhaften Speicherung, Sichtbarkeit für private Geräte und zum Watchlist-Auftrag gelesen."
);
const SESSION_INTRO = "Die Annahmen gelten nur für diese Sitzung und werden nicht gespeichert.";
const SESSION_CONFIRM = "Ich habe diese Annahmen für diese Sitzung geprüft.";

// Oldest first: ticker -> {facts, assessment, inputs, report}. The first two are requests
// {id, started, answered, state, view, message}, `inputs` is the confirmation form as typed and `report` the
// temporary valuation the server built from it; without a report nothing is confirmed.
const listings = new Map();
let capability = null;
let chosen = null;
let clearEpoch = 0;

const draftKey = (ticker) => `adhoc:${ticker}`;
const headers = () => (capability ? { "X-Adhoc-Capability": capability } : {});

/** Discard all in-memory ad-hoc tickers, capabilities and temporary drafts (called on sign-out). */
export function clearAdhocState() {
  clearEpoch += 1;
  for (const ticker of listings.keys()) forgetDraft(draftKey(ticker));
  listings.clear();
  capability = null;
  chosen = null;
}

onPrivateClear(clearAdhocState);

/** @returns {string[]} Tickers of this page, the oldest first. */
export const adhocTickers = () => [...listings.keys()];

/** @returns {?string} Chosen ticker; `null` while a company of the snapshot is chosen. */
export const adhocChoice = () => chosen;

/** Choose a ticker of this page, or none. */
export function chooseAdhoc(ticker) {
  chosen = listings.has(ticker) ? ticker : null;
}

/** File one request and keep the capability that alone can read it. */
async function submit(body, extraHeaders = {}) {
  const epoch = clearEpoch;
  const answer = await post("/api/adhoc/requests", body, { ...headers(), ...extraHeaders });
  if (epoch === clearEpoch) capability = answer.capability;
  return answer;
}

/** File the facts request of a ticker and choose it; a fourth ticker drops the oldest. */
async function addTicker(input) {
  const { id, ticker } = await submit({ kind: "facts", ticker: input });
  const previous = listings.get(ticker);
  listings.delete(ticker);
  // The server hands out a still pending request again, and its 20 minutes go on.
  listings.set(ticker, previous?.facts.id === id ? previous : { facts: { id, started: Date.now() } });
  for (const oldest of adhocTickers().slice(0, -MAX_LISTINGS)) {
    listings.delete(oldest);
    forgetDraft(draftKey(oldest));
  }
  chosen = ticker;
}

/**
 * Build the ticker field below the company picker.
 *
 * @param {string} hint Note of the server below the field.
 * @param {function(): void} added Runs once a ticker was filed and chosen.
 * @returns {Element} Form.
 */
export function adhocForm(hint, added) {
  const error = el("p", { class: "field-error", role: "alert" });
  const input = el("input", { id: "adhoc-ticker", type: "text", maxlength: 12, autocomplete: "off" });
  const button = el("button", { type: "submit", class: "action" }, "Ad hoc laden");
  const onsubmit = async (event) => {
    event.preventDefault();
    if (button.disabled) return;
    button.disabled = true;
    error.replaceChildren();
    try {
      await addTicker(input.value);
      input.value = "";
      added();
    } catch (cause) {
      error.replaceChildren(cause.message);
    }
    button.disabled = false;
  };
  return el(
    "form",
    { class: "field adhoc-form analysis-wide", onsubmit },
    el("label", { for: "adhoc-ticker" }, "Ticker ad hoc"),
    el("div", null, input, button),
    error,
    note(hint),
  );
}

/**
 * Offer the ad-hoc view of a company of the snapshot. Only its public ticker is sent.
 *
 * @param {string} ticker Verified ticker of the company.
 * @param {function(): void} added Runs once the ticker is chosen.
 * @returns {Element} Button with its explanation.
 */
export function adhocOffer(ticker, added) {
  const error = el("p", { class: "field-error", role: "alert" });
  const button = el("button", { type: "button", class: "action" }, `Einschätzung zu ${ticker} vorbereiten`);
  button.addEventListener("click", async () => {
    if (button.disabled) return;
    button.disabled = true;
    try {
      if (listings.has(ticker)) chooseAdhoc(ticker);
      else await addTicker(ticker);
      added();
    } catch (cause) {
      error.replaceChildren(cause.message);
      button.disabled = false;
    }
  });
  return el(
    "div", { class: "field adhoc-offer" }, button, error,
    note("Übermittelt nur das öffentliche Kürzel, weder Bestände noch Annahmen."),
  );
}

/** Say what an open state means where a timer on the Pi works on the requests. */
function timerHint(job, runningHint) {
  const state = job.state?.status;
  if (state === "running") return runningHint;
  // Only the server knows that a request is still waiting, so the time of its last answer counts.
  if (state === "queued" && job.answered - job.started >= STALL_LIMIT) return STALLED_HINT;
  return !state || state === "queued" ? QUEUED_HINT : null;
}

/**
 * Name the state of a request; the reason of a failure speaks for itself. `runningHint` is given for a
 * `live` server only, so the demo keeps its short states.
 */
function statusText(name, job, live, runningHint) {
  if (job.state?.status === "failed" && job.state.reason) return job.state.reason;
  if (job.message) return job.message;
  if (!job.state?.final && Date.now() - job.started >= POLL_LIMIT) return TIMEOUT_MESSAGE;
  const label = `${name} ${job.state?.label ?? "wartet"}`;
  const hint = live && timerHint(job, runningHint);
  return hint ? `${label}. ${hint}` : label;
}

/** A 404 is final: the request has expired or the server has forgotten it. */
function gone(error) {
  if (error.status !== 404) throw error;
  return { status: "failed", label: error.message, reason: error.message, final: true };
}

/**
 * Follow one request until it is final, 20 minutes are over or `node` has left the page, then fetch
 * its result. `draw` shows every new state.
 */
async function follow(job, node, draw, interval) {
  const path = `/api/adhoc/requests/${job.id}`;
  if (!job.state?.final && Date.now() - job.started < POLL_LIMIT) {
    await followRequest(job.id, job.started, (state) => {
      if (state.error) job.message = state.error.message;
      else Object.assign(job, { state, message: null, answered: Date.now() });
      draw();
    }, interval, POLL_LIMIT, {
      ask: () => api(path, headers()).catch(gone),
      // Another choice or another view has replaced this one.
      wanted: () => node.isConnected,
    });
  }
  if (job.state?.status === "done" && !job.view) {
    try {
      job.view = (await api(`${path}/result`, headers())).result;
      job.message = null;
    } catch (error) {
      job.message = error.message;
    }
    draw();
  }
}

/** Build one statement of the model with the facts and links it cites. */
function statement({ text, flag, sources }) {
  return el(
    "div",
    null,
    el("p", null, text),
    flag && el("p", { class: "note" }, flag),
    el("ul", { class: "facts note" }, sources.map(({ text: source, url }) => el(
      "li",
      null,
      url ? el("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, source) : source,
    ))),
  );
}

/** Build the checked answer of the model, or only the note that it was discarded. */
function assessmentContent({ title, rejected, meta, sections, drivers }) {
  if (rejected) return el("p", { class: "notice" }, rejected);
  return el(
    "div",
    { class: "position" },
    el("p", { class: "notice" }, title),
    meta.map(note),
    sections.map(({ title: heading, statements }) => [el("h4", null, heading), statements.map(statement)]),
    el("h4", null, drivers.title),
    detailTable(drivers),
  );
}

/**
 * Build the view of one ticker of this page. It follows the requests of the ticker while it is shown.
 *
 * @param {string} ticker One of `adhocTickers()`.
 * @param {object} [options]
 * @param {boolean} [options.live] A server whose Pi answers on a timer, not the demo.
 * @param {number} [options.interval] Milliseconds between two questions for a state.
 * @returns {Element} View that fills itself.
 */
export function adhocView(ticker, { live = false, interval = POLL_INTERVAL } = {}) {
  const listing = listings.get(ticker);
  // Separate parts, so a new state of the assessment leaves the form of the valuation alone.
  const facts = el("div", { class: "depot" });
  const valuation = el("div", { class: "position" });
  const result = el("div", { class: "position" });
  const assessment = el("div", { class: "depot" });
  const node = el(
    "section", { class: "depot adhoc" }, el("h2", null, `${ticker} · ad hoc`), facts, valuation, assessment,
  );

  const valuationTitle = () => el("h3", null, "Bewertung (Vorschau)");
  /** Send the confirmed inputs to a calculation of the server, which keeps none of them. */
  const calculate = (id, what) => post(
    `/api/adhoc/requests/${id}/${what}`,
    listing.inputs,
    what === "scenarios" ? { ...headers(), ...reportWriteHeaders() } : headers(),
  );

  /**
   * Build the confirmations of this session. Nothing is preselected; a changed answer withdraws the
   * confirmation, so no result stays beside inputs it does not belong to.
   */
  function confirmationForm({ facts: lines, choices, values, checks }) {
    const inputs = listing.inputs ??= {
      ...Object.fromEntries(choices.map(({ key }) => [key, ""])),
      ...Object.fromEntries(checks.map(({ key }) => [key, false])),
      values: Object.fromEntries(values.map(({ key }) => [key, ""])),
    };
    const errors = new Map();
    const formError = el("p", { class: "field-error", role: "alert" });
    const button = el("button", { type: "submit", class: "action" }, "Für diese Sitzung bestätigen");
    const change = (apply) => {
      apply();
      if (!listing.report) return;
      listing.report = null;
      forgetDraft(draftKey(ticker));
      result.replaceChildren();
      drawAssessment();
    };
    const errorOf = (key) => {
      const error = el("p", { class: "field-error" });
      errors.set(key, error);
      return error;
    };
    const onsubmit = async (event) => {
      event.preventDefault();
      if (button.disabled) return;
      button.disabled = true;
      for (const error of [...errors.values(), formError]) error.replaceChildren();
      const sent = JSON.stringify(inputs);
      try {
        const report = await calculate(listing.facts.id, "valuation");
        // An answer to inputs changed meanwhile confirms nothing.
        if (JSON.stringify(inputs) === sent) {
          listing.report = report;
          drawReport();
          drawAssessment();
        }
      } catch (cause) {
        formError.replaceChildren(cause.message);
        for (const [key, text] of Object.entries(cause.body?.errors ?? {})) {
          errors.get(key)?.replaceChildren(`Fehler: ${text}`);
        }
      }
      button.disabled = false;
    };
    return el(
      "form",
      { class: "position adhoc-confirm", onsubmit },
      note("Diese Angaben kann kein Anbieter belegen. Ohne sie wird nichts gerechnet, gespeichert werden sie nicht."),
      el("ul", { class: "facts note" }, lines.map((line) => el("li", null, line))),
      choices.map(({ key, label, options }) => el(
        "div",
        { class: "field" },
        el("label", { for: `adhoc-${key}` }, label),
        el(
          "select",
          { id: `adhoc-${key}`, onchange: (event) => change(() => { inputs[key] = event.target.value; }) },
          el("option", { value: "", selected: !inputs[key] }, "Bitte wählen"),
          options.map(({ value, label: text }) => el("option", { value, selected: inputs[key] === value }, text)),
        ),
        errorOf(key),
      )),
      values.map(({ key, label, help, suggestion }) => el(
        "div",
        { class: "field" },
        helpName(label, help),
        el("input", {
          "aria-label": label,
          type: "text",
          value: inputs.values[key],
          autocomplete: "off",
          oninput: (event) => change(() => { inputs.values[key] = event.target.value; }),
        }),
        errorOf(key),
        suggestion && note(suggestion),
      )),
      checks.map(({ key, label }) => el("div", null, el(
        "label",
        { class: "switch" },
        el("input", {
          type: "checkbox",
          checked: inputs[key],
          onchange: (event) => change(() => { inputs[key] = event.target.checked; }),
        }),
        label,
      ), errorOf(key))),
      button,
      formError,
    );
  }

  /** Draw the temporary report with the unsaved preview; without a confirmation there is none. */
  function drawReport() {
    if (!listing.report) {
      result.replaceChildren();
      return;
    }
    const { notice, data_notes: notes, history, scenario_choice: choice, scenarios, editor } = listing.report;
    const editing = (label, showResults) => draftEditor(
      ticker,
      // The intro already says that a session saves nothing.
      { ...editor, intro: [SESSION_INTRO], confirm_label: SESSION_CONFIRM, save_disabled: null },
      label,
      showResults,
      drawReport,
      {
        key: draftKey(ticker),
        savable: false,
        basis: { session: { facts_id: listing.facts.id, inputs: listing.inputs } },
        headers,
      },
    );
    result.replaceChildren(
      el("p", { class: "notice" }, notice),
      dataStatus(notes),
      el("div", { class: "position" }, historySection(history)),
      ...scenarioArea(choice, scenarios, editing),
    );
  }

  /** Draw the confirmations and the preview, or why this ticker has none. */
  function showValuation({ form, note: text }) {
    if (!form) {
      valuation.replaceChildren(valuationTitle(), el("p", { class: "notice" }, text));
      return;
    }
    valuation.replaceChildren(valuationTitle(), confirmationForm(form), result);
    drawReport();
  }

  /** Show the scenarios the server calculates from the drivers of the model, and offer to take them over. */
  async function drawProposal(box) {
    const { report, assessment: job } = listing;
    if (!listing.facts.view.valuation.form) return;
    if (!report) {
      box.replaceChildren(note("Die App rechnet die drei Szenarien, sobald die Angaben zur Bewertung bestätigt sind."));
      return;
    }
    // A changed confirmation or a new assessment makes an answer worthless.
    const current = () => listing.report === report && listing.assessment === job;
    const error = el("p", { class: "field-error", role: "alert" });
    const taken = el("p", { class: "note", role: "status" });
    box.replaceChildren(note("Szenarien werden gerechnet …"));
    let proposal;
    try {
      proposal = await calculate(job.id, "scenarios");
    } catch (cause) {
      if (current()) box.replaceChildren(el("p", { class: "notice" }, cause.message));
      return;
    }
    if (!current()) return;
    const button = el("button", { type: "button", class: "action" }, proposal.apply_label);
    button.addEventListener("click", async () => {
      if (button.disabled) return;
      button.disabled = true;
      error.replaceChildren();
      taken.replaceChildren();
      try {
        // Asked again: the server refuses once the session has expired or no longer fits.
        const fresh = await calculate(job.id, "scenarios");
        if (current()) {
          applyDrafts(draftKey(ticker), fresh);
          drawReport();
          // The editor stands far above this button.
          taken.replaceChildren("Alle drei Szenarien stehen jetzt oben unter „Bewertung (Vorschau)“.");
        }
      } catch (cause) {
        error.replaceChildren(cause.message);
      }
      button.disabled = false;
    });
    box.replaceChildren(
      el("h4", null, proposal.title), ...proposal.notes.map(note), ...detailTable(proposal.table).filter(Boolean),
      button, taken, error,
    );
  }

  /** Build the consent, unchecked every time, and the button that needs it. */
  function consentForm() {
    const session = getReportSession();
    const needsArchiveAuth = session.enabled;
    if (needsArchiveAuth) {
      if (session.error) {
        return el(
          "div",
          { class: "position" },
          live && note(LIMIT_NOTE),
          el("p", { class: "notice" }, `Anmeldestatus derzeit nicht verfügbar: ${session.error}`),
          el("div", { class: "report-actions" }, el(
            "button",
            { type: "button", class: "action", onclick: () => loadReportSession({ force: true }) },
            "Status erneut prüfen",
          )),
        );
      }
      if (!session.authConfigured) {
        return el(
          "div",
          { class: "position" },
          live && note(LIMIT_NOTE),
          el(
            "p",
            { class: "notice" },
            "Einschätzungen mit Archivierung sind gesperrt: Die Besitzeranmeldung ist nicht eingerichtet. "
            + "Faktenabruf, vorhandene Berichte und PDFs bleiben nutzbar.",
          ),
        );
      }
      if (!session.owner) {
        return el(
          "div",
          { class: "position" },
          live && note(LIMIT_NOTE),
          el(
            "p",
            { class: "notice" },
            "Nur Lesezugriff: Für eine Einschätzung mit dauerhafter Speicherung bitte als Besitzer anmelden. "
            + "Faktenabruf, vorhandene Berichte und PDFs bleiben nutzbar.",
          ),
          el("div", { class: "report-actions" }, el("a", { class: "action", href: LOGIN_PATH }, "Anmelden")),
        );
      }
      if (!session.writerEnabled) {
        return el(
          "div",
          { class: "position" },
          live && note(LIMIT_NOTE),
          el(
            "p",
            { class: "notice" },
            "Schreibzugriffe auf Berichte sind derzeit deaktiviert. "
            + "Faktenabruf, vorhandene Berichte und PDFs bleiben nutzbar.",
          ),
        );
      }
    }
    const error = el("p", { class: "field-error", role: "alert" });
    const button = el("button", { type: "button", class: "action" }, "Analyse anfordern");
    const box = el("input", { type: "checkbox" });
    const archiveBox = needsArchiveAuth ? el("input", { type: "checkbox" }) : null;
    let submitting = false;
    const syncButton = () => {
      button.disabled = submitting || !box.checked || Boolean(archiveBox && !archiveBox.checked);
    };
    box.addEventListener("change", syncButton);
    archiveBox?.addEventListener("change", syncButton);
    syncButton();
    button.addEventListener("click", async () => {
      if (submitting || !box.checked || (archiveBox && !archiveBox.checked)) return;
      submitting = true;
      error.replaceChildren();
      syncButton();
      try {
        const body = { kind: "assessment", ticker, facts_id: listing.facts.id, consent: true };
        if (needsArchiveAuth) body.archival_notice = true;
        const { id } = await submit(body, needsArchiveAuth ? reportWriteHeaders() : {});
        listing.assessment = { id, started: Date.now() };
        drawAssessment();
        follow(listing.assessment, node, drawAssessment, interval);
      } catch (cause) {
        error.replaceChildren(cause.message);
        if (needsArchiveAuth && (cause.status === 401 || cause.status === 403)) loadReportSession({ force: true });
        submitting = false;
        syncButton();
      }
    });
    const consent = `Ich stimme zu, dass ein Sprachmodell die öffentlichen Fakten zu ${ticker} auswertet.`;
    const noticeText = session.archivalNotice?.text || DEFAULT_ARCHIVAL_NOTICE;
    return el(
      "div",
      { class: "position" },
      live && note(LIMIT_NOTE),
      needsArchiveAuth && [
        el("p", { class: "notice" }, noticeText),
        note(ARCHIVAL_CONSEQUENCE_NOTE),
      ],
      el("label", { class: "switch" }, box, consent),
      archiveBox && el("label", { class: "switch" }, archiveBox, ARCHIVAL_CONFIRM_LABEL),
      button,
      error,
    );
  }

  /** Fetch the independent local, R2 and Watchlist statuses for a confirmed saved report. */
  async function loadArchiveDetail(job, force = false) {
    const reportId = job.state?.archive?.report_id;
    if (!isReportId(reportId)) return;
    if (job.archiveLoading || (!force && job.archiveDetail && job.archiveDetailId === reportId)) return;
    job.archiveLoading = true;
    job.archiveDetailError = null;
    try {
      const detail = await api(`/api/reports/${reportId}`);
      if (job.state?.archive?.report_id === reportId) {
        job.archiveDetail = detail;
        job.archiveDetailId = reportId;
      }
    } catch (error) {
      job.archiveDetailError = error.message || "Detailstatus konnte nicht abgerufen werden.";
    } finally {
      job.archiveLoading = false;
    }
    if (node.isConnected) drawAssessment();
  }

  /** Refresh the server-side archival status of a finished job without restarting the model. */
  async function refreshArchiveStatus(job) {
    if (job.archiveStatusLoading) return;
    job.archiveStatusLoading = true;
    drawAssessment();
    try {
      const state = await api(`/api/adhoc/requests/${job.id}`, headers());
      job.state = state;
      job.message = null;
      job.answered = Date.now();
    } catch (error) {
      job.message = error.message;
    } finally {
      job.archiveStatusLoading = false;
    }
    if (node.isConnected) drawAssessment();
  }

  /** Render the server-confirmed archival outcome separately from the model result. */
  function archiveStatusBox(job) {
    const archive = job?.state?.archive;
    if (!archive) return null;
    if (archive.state === "pending") {
      return el(
        "div",
        { class: "position archive-status", role: "status" },
        el("h4", null, "Archivierung"),
        el("p", { class: "notice" }, "Archivierung ausstehend – Bericht wird nach Abschluss gespeichert."),
        el(
          "div",
          { class: "report-actions" },
          el(
            "button",
            {
              type: "button",
              class: "action",
              disabled: Boolean(job.archiveStatusLoading),
              onclick: () => refreshArchiveStatus(job),
            },
            job.archiveStatusLoading ? "Wird geprüft …" : "Status erneut prüfen",
          ),
        ),
      );
    }
    if (archive.state === "unsaved") {
      return el(
        "div",
        { class: "position archive-status", role: "alert" },
        el("h4", null, "Archivierung fehlgeschlagen"),
        el("p", { class: "notice" }, archive.reason || "Der Bericht konnte derzeit nicht gespeichert werden."),
        note(
          "Das vorläufige Ergebnis bleibt bis zum regulären Ablauf sichtbar. Es wurde kein Watchlist-Auftrag angelegt. "
          + "Der nächste Lauf versucht die Speicherung automatisch erneut, ohne das Modell neu zu starten.",
        ),
        el(
          "div",
          { class: "report-actions" },
          el(
            "button",
            {
              type: "button",
              class: "action",
              disabled: Boolean(job.archiveStatusLoading),
              onclick: () => refreshArchiveStatus(job),
            },
            job.archiveStatusLoading ? "Wird geprüft …" : "Status erneut prüfen",
          ),
        ),
      );
    }
    if (archive.state === "deleted") {
      return el(
        "div",
        { class: "position archive-status", role: "status" },
        el("h4", null, "Archivierung"),
        el("p", { class: "notice" }, "Dieser Bericht wurde bereits gelöscht und wird nicht erneut angelegt."),
      );
    }
    if (archive.state === "saved" && isReportId(archive.report_id)) {
      if (!job.archiveDetail && !job.archiveLoading && !job.archiveDetailError) {
        loadArchiveDetail(job);
      }
      const detailHref = reportDetailHref(archive.report_id);
      const statuses = job.archiveDetail?.statuses ?? null;
      return el(
        "div",
        { class: "position archive-status", role: "status" },
        el("h4", null, "Bericht gespeichert"),
        statuses
          ? statusList([
            localStatusView(statuses.local),
            replicaStatusView(statuses.replica),
            watchlistStatusView(statuses.watchlist),
          ])
          : note(
            job.archiveDetailError
              ? `Detailstatus derzeit nicht verfügbar: ${job.archiveDetailError}`
              : "R2- und Watchlist-Status werden geladen …",
          ),
        el(
          "div",
          { class: "report-actions" },
          detailHref && el("a", { class: "action", href: detailHref }, "Bericht öffnen"),
          el(
            "button",
            {
              type: "button",
              class: "action",
              disabled: Boolean(job.archiveLoading),
              onclick: () => loadArchiveDetail(job, true),
            },
            job.archiveLoading ? "Wird geprüft …" : "Status erneut prüfen",
          ),
        ),
      );
    }
    return null;
  }

  /** Show the request for an assessment, its state or its answer. */
  function drawAssessment() {
    if (!listings.has(ticker)) {
      assessment.replaceChildren();
      return;
    }
    const job = listing.assessment;
    const over = job && (job.state?.status === "failed"
      || (!job.state?.final && Date.now() - job.started >= POLL_LIMIT));
    assessment.replaceChildren(el("h3", null, "Einschätzung durch ein Sprachmodell"));
    const archiveBox = archiveStatusBox(job);
    if (archiveBox) assessment.append(archiveBox);
    if (job?.view) {
      assessment.append(assessmentContent(job.view));
      if (!job.view.rejected) {
        const proposal = el("div", { class: "position" });
        assessment.append(proposal);
        drawProposal(proposal);
      }
    }
    else if (job) {
      const text = statusText("Einschätzung", job, live, ASSESSMENT_RUNNING_HINT);
      assessment.append(el("p", { class: "notice", role: "status" }, text));
    }
    if (!job || over) assessment.append(consentForm());
  }

  /** Show the state of the facts request; once it has a result, the facts and what builds on them. */
  function drawFacts() {
    if (!listings.has(ticker)) {
      facts.replaceChildren(el("p", { class: "notice", role: "status" }, "Sitzung beendet. Ad-hoc-Daten wurden gelöscht."));
      valuation.replaceChildren();
      assessment.replaceChildren();
      return;
    }
    const { view } = listing.facts;
    if (!view) {
      const text = statusText("Datenabruf", listing.facts, live, FACTS_RUNNING_HINT);
      facts.replaceChildren(el("p", { class: "notice", role: "status" }, text));
      return;
    }
    facts.replaceChildren(
      el("p", { class: "notice" }, view.note),
      note(`Stand der Fakten: ${view.as_of}`),
      ...view.tables.map((table) => el("div", { class: "position" }, el("h3", null, table.title), detailTable(table))),
    );
    showValuation(view.valuation);
    drawAssessment();
    if (listing.assessment) follow(listing.assessment, node, drawAssessment, interval);
  }

  const unsubscribeSession = onReportSessionChange(() => {
    if (!node.isConnected) {
      unsubscribeSession();
      return;
    }
    if (!listings.has(ticker)) {
      drawFacts();
      return;
    }
    if (listing.facts?.view) drawAssessment();
  });

  drawFacts();
  follow(listing.facts, node, drawFacts, interval);
  return node;
}
