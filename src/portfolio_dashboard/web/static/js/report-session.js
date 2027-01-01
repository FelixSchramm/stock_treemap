/**
 * In-memory owner session state for protected report writes, archival consent and Claude import (#549).
 *
 * The CSRF token and auth state live in memory only: nothing is written to localStorage, sessionStorage,
 * the URL or the shared ETag cache. Signing out clears all registered private UI state immediately.
 */
import { api, clearPrivateCache, post } from "./api.js";
import { el } from "./dom.js";
import { formatIsoDe } from "./report-status.js";

const SESSION_PATH = "/api/reports/auth/session";
const LOGIN_PATH = "/api/reports/auth/login";
const LOGOUT_PATH = "/api/reports/auth/logout";

export const DEFAULT_ARCHIVAL_NOTICE = (
  "Diese Einschätzung wird dauerhaft im privaten Berichtsarchiv gespeichert "
  + "(abrufbar für Geräte im privaten Netz; Löschen nur nach ausdrücklicher Bestätigung)."
);

const initialState = () => ({
  loaded: false,
  enabled: false,
  error: null,
  authenticated: false,
  owner: false,
  authConfigured: false,
  writerEnabled: false,
  expiresAt: null,
  archivalNotice: null,
});

let state = initialState();
// Held exclusively in module memory and never exposed on snapshots or stored in browser storage.
let csrfToken = null;
let inflightLoad = null;
let signingOut = false;
let barMessage = null;

const changeListeners = new Set();
const clearListeners = new Set();

/** Notify all UI subscribers about an updated session snapshot. */
function notify() {
  const snapshot = getReportSession();
  for (const listener of [...changeListeners]) listener(snapshot);
}

/** Wipe session credentials, private API cache entries and all registered private UI state. */
function clearSessionAndPrivateState() {
  csrfToken = null;
  state = {
    ...state,
    authenticated: false,
    owner: false,
    expiresAt: null,
  };
  clearPrivateCache();
  for (const listener of [...clearListeners]) listener();
}

/** Drop the report session and all registered private state when the app account goes. */
export function endReportSession() {
  clearSessionAndPrivateState();
}

/**
 * Return a safe read-only snapshot of the current report session (without the CSRF token).
 *
 * @returns {object} Session capabilities for rendering controls and notices.
 */
export function getReportSession() {
  return {
    ...state,
    canWrite: Boolean(
      state.enabled && state.authenticated && state.owner && state.writerEnabled && csrfToken,
    ),
  };
}

/**
 * Return the `X-Report-CSRF` header for owner-authenticated POST requests, or an empty object.
 *
 * @returns {object} Header map safe to spread into `fetch` headers.
 */
export function reportWriteHeaders() {
  return csrfToken ? { "X-Report-CSRF": csrfToken } : {};
}

/**
 * Subscribe to session state updates.
 *
 * @param {function(object): void} listener Called with the new session snapshot.
 * @returns {function(): void} Unsubscribe callback.
 */
export function onReportSessionChange(listener) {
  changeListeners.add(listener);
  return () => changeListeners.delete(listener);
}

/**
 * Register a callback invoked whenever sign-out clears private UI state.
 *
 * @param {function(): void} listener Reset function of a private module (ad-hoc, import, ...).
 * @returns {function(): void} Unregister callback.
 */
export function onPrivateClear(listener) {
  clearListeners.add(listener);
  return () => clearListeners.delete(listener);
}

/**
 * Fetch the current owner session state from the protected backend.
 *
 * A `404` means the feature is off or running in demo mode; no controls are shown in that case.
 *
 * @param {object} [options]
 * @param {boolean} [options.force] Ignore any in-flight request and fetch again.
 * @returns {Promise<object>} Updated session snapshot.
 */
export async function loadReportSession({ force = false } = {}) {
  if (inflightLoad && !force) return inflightLoad;
  const work = (async () => {
    try {
      const answer = await api(SESSION_PATH);
      const isOwner = Boolean(answer.authenticated && answer.owner);
      csrfToken = isOwner && typeof answer.csrf_token === "string" && answer.csrf_token
        ? answer.csrf_token
        : null;
      state = {
        loaded: true,
        enabled: true,
        error: null,
        authenticated: Boolean(answer.authenticated),
        owner: isOwner,
        authConfigured: Boolean(answer.auth_configured),
        writerEnabled: Boolean(answer.writer_enabled),
        expiresAt: typeof answer.expires_at === "string" ? answer.expires_at : null,
        archivalNotice: answer.archival_notice?.text
          ? { version: answer.archival_notice.version ?? 1, text: answer.archival_notice.text }
          : { version: 1, text: DEFAULT_ARCHIVAL_NOTICE },
      };
    } catch (error) {
      csrfToken = null;
      if (error.status === 404) {
        state = { ...initialState(), loaded: true, enabled: false };
      } else {
        state = {
          ...state,
          loaded: true,
          enabled: true,
          error: error.message || "Anmeldestatus konnte nicht geladen werden.",
          authenticated: false,
          owner: false,
          expiresAt: null,
        };
      }
    }
    notify();
    return getReportSession();
  })();
  inflightLoad = work;
  try {
    return await work;
  } finally {
    if (inflightLoad === work) inflightLoad = null;
  }
}

/**
 * Sign out via the protected POST endpoint and clear all private in-memory UI state.
 *
 * @returns {Promise<{ok: boolean, message: string}>} Server-confirmed outcome.
 */
export async function signOutReportSession() {
  if (signingOut) return { ok: false, message: "Abmeldung läuft bereits." };
  signingOut = true;
  barMessage = null;
  try {
    await post(LOGOUT_PATH, {}, reportWriteHeaders());
    clearSessionAndPrivateState();
    barMessage = { text: "Abgemeldet. Private Sitzungsdaten wurden gelöscht.", isError: false };
    notify();
    return { ok: true, message: barMessage.text };
  } catch (error) {
    if (error.status === 401) {
      clearSessionAndPrivateState();
      barMessage = { text: "Sitzung war bereits abgelaufen. Private Sitzungsdaten wurden gelöscht.", isError: false };
      notify();
      return { ok: true, message: barMessage.text };
    }
    const text = error.message || "Abmeldung konnte nicht bestätigt werden.";
    barMessage = { text, isError: true };
    notify();
    return { ok: false, message: text };
  } finally {
    signingOut = false;
  }
}

/** Reset module state for isolated tests only. */
export function resetReportSessionForTest() {
  csrfToken = null;
  inflightLoad = null;
  signingOut = false;
  barMessage = null;
  state = initialState();
  changeListeners.clear();
  clearListeners.clear();
}

/** Build the compact German owner status and navigation bar (hidden when feature is off / demo). */
export function mountReportBar(container) {
  function draw() {
    const session = getReportSession();
    if (!session.loaded || !session.enabled) {
      container.hidden = true;
      container.replaceChildren();
      return;
    }
    container.hidden = false;
    const statusParts = [];
    if (session.error) {
      statusParts.push(`Berichte: ${session.error}`);
    } else if (!session.authConfigured) {
      statusParts.push("Berichte: Nur Lesezugriff (Besitzeranmeldung nicht eingerichtet).");
    } else if (!session.owner) {
      statusParts.push("Berichte: Nur Lesezugriff · nicht angemeldet.");
    } else if (!session.writerEnabled) {
      statusParts.push("Berichte: Besitzer angemeldet · Schreibzugriff pausiert.");
    } else {
      const expiry = session.expiresAt ? ` (bis ${formatIsoDe(session.expiresAt)})` : "";
      statusParts.push(`Berichte: Besitzer angemeldet${expiry}`);
    }

    const actions = [
      el("a", { class: "report-bar-link", href: "#/berichte" }, "Berichte"),
      el("a", { class: "report-bar-link", href: "#/import" }, "Claude-Import"),
    ];
    if (session.error) {
      actions.push(el(
        "button",
        {
          type: "button",
          class: "report-bar-action",
          onclick: () => loadReportSession({ force: true }),
        },
        "Erneut prüfen",
      ));
    } else if (session.owner) {
      actions.push(el(
        "button",
        {
          type: "button",
          class: "report-bar-action",
          disabled: signingOut,
          onclick: () => signOutReportSession(),
        },
        signingOut ? "Abmelden …" : "Abmelden",
      ));
    } else if (session.authConfigured) {
      actions.push(el("a", { class: "report-bar-action", href: LOGIN_PATH }, "Anmelden"));
    }

    const children = [
      el("span", { class: "report-bar-status", role: "status" }, statusParts.join(" ")),
      el("div", { class: "report-bar-actions" }, actions),
    ];
    if (barMessage) {
      children.push(el(
        "p",
        {
          class: barMessage.isError ? "field-error report-bar-message" : "note report-bar-message",
          role: barMessage.isError ? "alert" : "status",
        },
        barMessage.text,
      ));
    }
    container.replaceChildren(...children);
  }

  const unsubscribe = onReportSessionChange(draw);
  draw();
  loadReportSession();
  return unsubscribe;
}

export { LOGIN_PATH };
