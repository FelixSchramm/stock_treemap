/**
 * "Aktualisieren" in the status bar: files a request for the data of the open view and follows it until
 * the backend is done.
 */
import { readAnalysisChoice } from "./analysis-state.js";
import { api, post } from "./api.js";
import { parseRoute } from "./router.js";

const TIMEOUT_MESSAGE = "Status unbekannt – später neu laden";

/**
 * Choose the run that renews what a route shows.
 *
 * @param {string} hash `location.hash`.
 * @returns {{kind: string, key: ?string}} Body of `POST /api/requests`.
 */
export function refreshRequest(hash) {
  const { tab, sub, query } = parseRoute(hash);
  // "Innerer Wert" lists all stocks and is not part of a company run.
  if (!tab.subs || sub === "innerer-wert") return { kind: "full", key: null };
  return { kind: "company", key: readAnalysisChoice(query).company };
}

// What each kind of run renews, from the server; null where no run can be requested.
let notes = null;

/**
 * Write what the button renews in the open view; the handbook shows no snapshot data.
 *
 * @param {Element} node Text element below the status bar.
 */
export function showRefreshNote(node) {
  const { hash } = location;
  const tabId = parseRoute(hash).tab.id;
  node.textContent = (tabId === "handbuch" || tabId === "import" || tabId === "berichte")
    ? ""
    : notes?.[refreshRequest(hash).kind] ?? "";
}

/**
 * Ask for the state of one request until it is final or the time is up.
 *
 * @param {string} id Request id of `POST /api/requests` or `POST /api/assumptions/<identity>`.
 * @param {number} started Time of the request.
 * @param {function(object): void} report Receives every answer; `{error}` instead if there was none.
 * @param {number} interval Milliseconds between two questions for the state.
 * @param {number} limit Milliseconds until an unfinished request is given up.
 * @param {object} [options]
 * @param {function(): Promise<object>} [options.ask] Asks for the state where it has a path of its own.
 * @param {function(): boolean} [options.wanted] Whether anybody still looks; nothing is asked otherwise.
 * @returns {Promise<void>} Settles once nothing more is asked.
 */
export async function followRequest(id, started, report, interval = 10_000, limit = 30 * 60_000, {
  ask = () => api(`/api/requests/${id}`), wanted = () => true,
} = {}) {
  for (;;) {
    await new Promise((resolve) => setTimeout(resolve, interval));
    if (!wanted()) return;
    // An error only means offline or a server restart: the request goes on without this page.
    const state = await ask().catch((error) => ({ error }));
    if (!wanted()) return;
    report(state);
    if (state.final) return;
    if (Date.now() - started >= limit) {
      report({ error: new Error(TIMEOUT_MESSAGE) });
      return;
    }
  }
}

/**
 * Wire the button; it stays disabled with the server's note where requests are impossible (demo).
 *
 * @param {Element} button "Aktualisieren".
 * @param {Element} node Text element for the state of the request.
 * @param {Element} noteNode Text element for what the run renews, see `showRefreshNote`.
 * @param {function(): void} reload Shows the new data; called when a request is done.
 * @param {number} interval Milliseconds between two questions for the state.
 * @param {number} limit Milliseconds until an unfinished request is given up.
 * @returns {Promise<void>} Settles once the button is ready.
 */
export async function watchRefresh(button, node, noteNode, reload, interval, limit) {
  /** Write only a real change, so a screen reader does not announce the same state every time. */
  function show(message) {
    if (node.textContent !== message) node.textContent = message;
  }

  /** Show one answer and the new data once it is there. */
  function report(state) {
    show(state.error ? state.error.message : `Aktualisierung ${state.label}`);
    if (state.reload) reload();
  }

  button.addEventListener("click", async () => {
    button.disabled = true;
    const started = Date.now();
    try {
      const { id, label } = await post("/api/requests", refreshRequest(location.hash));
      show(`Aktualisierung ${label}`);
      await followRequest(id, started, report, interval, limit);
    } catch (error) {
      show(error.message);
    }
    button.disabled = false;
  });

  // Without an answer the button works: a tap then names the error itself.
  const { available, message, notes: texts = null } = await api("/api/requests").catch(() => ({ available: true }));
  notes = texts;
  showRefreshNote(noteNode);
  button.disabled = !available;
  if (!available) show(message);
}
