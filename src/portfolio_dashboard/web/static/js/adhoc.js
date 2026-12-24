/**
 * Ad-hoc tickers of the analysis tabs (#156): the ticker field, the choices of this page and the view of
 * one ticker with its dated facts, the unsaved DCF preview and the optional model assessment.
 *
 * So far only the demo shows it, where the server answers the contract of #153 with invented data.
 * Everything lives in memory, so a reload forgets every choice; nothing goes into the address or into
 * browser storage.
 */
import { api, post } from "./api.js";
import { el } from "./dom.js";
import { followRequest } from "./refresh.js";
import { detailTable, scenarioArea } from "./valuation-detail.js";
import { draftEditor, forgetDraft } from "./valuation-editor.js";
import { note } from "./view.js";

const MAX_LISTINGS = 3;
const POLL_INTERVAL = 2_000;
const POLL_LIMIT = 20 * 60_000;
const TIMEOUT_MESSAGE = "Status unbekannt – später neu laden";
const SESSION_INTRO = "Die Annahmen gelten nur für diese Sitzung und werden nicht gespeichert.";
const SESSION_CONFIRM = "Ich habe diese Annahmen für diese Sitzung geprüft.";

// Oldest first: ticker -> {facts, assessment}, each a request {id, started, state, view, message}.
const listings = new Map();
let capability = null;
let chosen = null;

const draftKey = (ticker) => `adhoc:${ticker}`;
const headers = () => (capability ? { "X-Adhoc-Capability": capability } : {});

/** @returns {string[]} Tickers of this page, the oldest first. */
export const adhocTickers = () => [...listings.keys()];

/** @returns {?string} Chosen ticker; `null` while a company of the snapshot is chosen. */
export const adhocChoice = () => chosen;

/** Choose a ticker of this page, or none. */
export function chooseAdhoc(ticker) {
  chosen = listings.has(ticker) ? ticker : null;
}

/** File one request and keep the capability that alone can read it. */
async function submit(body) {
  const answer = await post("/api/adhoc/requests", body, headers());
  capability = answer.capability;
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

/** Name the state of a request; the reason of a failure speaks for itself. */
function statusText(name, job) {
  if (job.state?.status === "failed" && job.state.reason) return job.state.reason;
  if (job.message) return job.message;
  if (!job.state?.final && Date.now() - job.started >= POLL_LIMIT) return TIMEOUT_MESSAGE;
  return `${name} ${job.state?.label ?? "wartet"}`;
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
      else Object.assign(job, { state, message: null });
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
 * @param {number} interval Milliseconds between two questions for a state.
 * @returns {Element} View that fills itself.
 */
export function adhocView(ticker, interval = POLL_INTERVAL) {
  const listing = listings.get(ticker);
  // Separate parts, so a new state of the assessment leaves the form of the valuation alone.
  const facts = el("div", { class: "depot" });
  const valuation = el("div", { class: "position" });
  const assessment = el("div", { class: "depot" });
  const node = el(
    "section", { class: "depot adhoc" }, el("h2", null, `${ticker} · ad hoc`), facts, valuation, assessment,
  );

  /** Draw the unsaved DCF preview, or why this ticker has none. */
  async function showValuation({ identity, note: text }) {
    const title = el("h3", null, "Bewertung (Vorschau)");
    if (!identity) {
      valuation.replaceChildren(title, el("p", { class: "notice" }, text));
      return;
    }
    valuation.replaceChildren(title, note("Bewertung wird geladen …"));
    let data;
    try {
      data = await api(`/api/valuation/${encodeURIComponent(identity)}`);
    } catch (error) {
      data = { available: false, message: error.message };
    }
    if (!data.available) {
      valuation.replaceChildren(title, note(data.message));
      return;
    }
    const editing = data.editor && ((label, showResults) => draftEditor(
      identity,
      { ...data.editor, intro: [SESSION_INTRO], confirm_label: SESSION_CONFIRM },
      label,
      // Nothing was saved for this ticker, so no stored value stands beside the preview.
      (preview) => showResults(preview && { ...preview, stored_note: null }),
      () => showValuation({ identity, note: text }),
      { key: draftKey(ticker), savable: false },
    ));
    const scenarios = data.scenarios.map((scenario) => ({ ...scenario, assumptions: null }));
    valuation.replaceChildren(
      title, el("p", { class: "notice" }, text), ...scenarioArea(data.scenario_choice, scenarios, editing),
    );
  }

  /** Build the consent, unchecked every time, and the button that needs it. */
  function consentForm() {
    const error = el("p", { class: "field-error", role: "alert" });
    const button = el("button", { type: "button", class: "action" }, "Analyse anfordern");
    const box = el("input", {
      type: "checkbox",
      onchange: (event) => {
        button.disabled = !event.target.checked;
      },
    });
    button.disabled = true;
    button.addEventListener("click", async () => {
      if (!box.checked) return;
      button.disabled = true;
      try {
        const { id } = await submit({ kind: "assessment", ticker, facts_id: listing.facts.id, consent: true });
        listing.assessment = { id, started: Date.now() };
        drawAssessment();
        follow(listing.assessment, node, drawAssessment, interval);
      } catch (cause) {
        error.replaceChildren(cause.message);
        button.disabled = false;
      }
    });
    const consent = `Ich stimme zu, dass ein Sprachmodell die öffentlichen Fakten zu ${ticker} auswertet.`;
    return el("div", { class: "position" }, el("label", { class: "switch" }, box, consent), button, error);
  }

  /** Show the request for an assessment, its state or its answer. */
  function drawAssessment() {
    const job = listing.assessment;
    const over = job && (job.state?.status === "failed"
      || (!job.state?.final && Date.now() - job.started >= POLL_LIMIT));
    assessment.replaceChildren(el("h3", null, "Einschätzung durch ein Sprachmodell"));
    if (job?.view) assessment.append(assessmentContent(job.view));
    else if (job) assessment.append(el("p", { class: "notice", role: "status" }, statusText("Einschätzung", job)));
    if (!job || over) assessment.append(consentForm());
  }

  /** Show the state of the facts request; once it has a result, the facts and what builds on them. */
  function drawFacts() {
    const { view } = listing.facts;
    if (!view) {
      facts.replaceChildren(el("p", { class: "notice", role: "status" }, statusText("Datenabruf", listing.facts)));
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

  drawFacts();
  follow(listing.facts, node, drawFacts, interval);
  return node;
}
