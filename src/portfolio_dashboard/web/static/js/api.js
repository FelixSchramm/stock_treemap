/**
 * JSON client of the Depot API with an in-memory ETag cache: an unchanged answer costs a body-less 304.
 */

// Every company and choice of the analysis tabs is a path of its own, so the oldest answers go.
const CACHE_LIMIT = 40;
const cache = new Map();
// Set once the account of this page is gone: from then on only the session routes work.
let closed = false;
let denied = () => {};

const isSessionPath = (path) => path.startsWith("/api/auth/");
const never = () => new Promise(() => {});

/** Tell whether a path carries session, report, or ad-hoc data that must never enter the cache. */
function isPrivatePath(path) {
  return path === "/api/reports"
    || path.startsWith("/api/reports/")
    || path.startsWith("/api/reports?")
    || path.startsWith("/api/adhoc/")
    || path.startsWith("/api/accounts")
    || path.startsWith("/api/auth/");
}

/** Drop any private entries from the in-memory response cache (called on sign-out). */
export function clearPrivateCache() {
  for (const key of [...cache.keys()]) {
    if (isPrivatePath(key)) cache.delete(key);
  }
}

/**
 * Forget every answer and deliver none any more, open requests included. The next account gets a new page.
 */
export function closeApi() {
  closed = true;
  cache.clear();
}

/** Name who checks the session again when a protected route refuses a request. */
export function onDenied(listener) {
  denied = listener;
}

/** Hand an outcome to its caller only while this page still belongs to the account that asked. */
async function whileOpen(path, request) {
  if (isSessionPath(path)) return request();
  if (closed) return never();
  try {
    const answer = await request();
    return closed ? never() : answer;
  } catch (error) {
    if (closed) return never();
    if (error.status === 401 || error.status === 403) denied();
    throw error;
  }
}

/** Name the reason the server gives for an error, else its HTTP status. */
function errorMessage(status, answer) {
  // FastAPI's own validation errors are lists, not a text for the user.
  const detail = answer?.detail;
  return typeof detail === "string" && detail.trim() ? detail : `Der Server meldet einen Fehler (HTTP ${status}).`;
}

/**
 * Build a URL path with encoded non-empty query parameters.
 *
 * @param {string} path Same-origin path such as `/api/reports`.
 * @param {object} [params] Key-value map; null, undefined and empty strings are omitted.
 * @returns {string} Path with optional `?query` suffix.
 */
export function buildQuery(path, params = {}) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params ?? {})) {
    if (value === null || value === undefined || value === "") continue;
    search.set(key, String(value));
  }
  const query = search.toString();
  return query ? `${path}?${query}` : path;
}

/**
 * Fetch one API path.
 *
 * @param {string} path Same-origin path such as `/api/status`.
 * @param {object} [headers] Further request headers, such as a session capability.
 * @returns {Promise<*>} Parsed JSON body; the cached one when the server answers `304`.
 * @throws {Error} With a German message when the server is unreachable, reports an error (its reason, if
 *   it gives one, and its `status`) or sends an unreadable body.
 */
export function api(path, headers = {}) {
  return whileOpen(path, () => sendGet(path, headers));
}

/** Send one GET request, revalidating a cached answer. */
async function sendGet(path, headers) {
  const noCache = isPrivatePath(path);
  const cached = noCache ? null : cache.get(path);
  let response;
  try {
    const options = { headers: cached ? { ...headers, "If-None-Match": cached.etag } : headers };
    if (noCache) options.cache = "no-store";
    response = await fetch(path, options);
  } catch (cause) {
    throw new Error("Der Server ist nicht erreichbar.", { cause });
  }
  // Parsed anew for every call, so a caller changing its copy cannot alter the cache.
  if (response.status === 304 && cached) return JSON.parse(cached.text);
  if (!response.ok) {
    const answer = await response.json().catch(() => null);
    throw Object.assign(new Error(errorMessage(response.status, answer)), {
      status: response.status,
      body: answer,
    });
  }
  let text;
  let body;
  try {
    text = await response.text();
    body = JSON.parse(text);
  } catch (cause) {
    throw new Error("Die Antwort des Servers ist nicht lesbar.", { cause });
  }
  if (!noCache && !closed) {
    const etag = response.headers.get("ETag");
    cache.delete(path);
    if (etag) cache.set(path, { etag, text });
    if (cache.size > CACHE_LIMIT) cache.delete(cache.keys().next().value);
  }
  return body;
}

/** Send one POST request body and parse its JSON answer. */
async function sendPost(path, body, contentType, headers) {
  // The session routes bring their own proof: a member or an expired session may still sign out.
  if (globalThis.document?.documentElement?.dataset?.hosted === "true" && !isSessionPath(path)) {
    const session = await api("/api/auth/session");
    if (session?.owner !== true || !session.csrf_token) {
      throw Object.assign(new Error("Eine gültige Besitzeranmeldung ist erforderlich."), { status: 403 });
    }
    headers = { ...headers, "X-CSRF-Token": session.csrf_token };
    if (closed) return never();
  }
  let response;
  try {
    const options = {
      method: "POST",
      headers: { "Content-Type": contentType, ...headers },
      body,
    };
    if (isPrivatePath(path)) options.cache = "no-store";
    if (path === "/api/auth/session") options.redirect = "error";
    response = await fetch(path, options);
  } catch (cause) {
    throw new Error("Der Server ist nicht erreichbar.", { cause });
  }
  if (response.status === 204) return null;
  const answer = await response.json().catch(() => null);
  if (!response.ok) {
    throw Object.assign(new Error(errorMessage(response.status, answer)), { status: response.status, body: answer });
  }
  if (!answer) throw new Error("Die Antwort des Servers ist nicht lesbar.");
  return answer;
}

/**
 * Send one JSON body.
 *
 * @param {string} path Same-origin path such as `/api/requests`.
 * @param {object} body Request body.
 * @param {object} [headers] Further request headers, such as a session capability.
 * @returns {Promise<*>} Parsed JSON answer, or null for an empty one (`204`).
 * @throws {Error} With a German message, for a refusal the reason the server gives; a refusal also carries
 *   `status` and `body`, which may name more than its text.
 */
export async function post(path, body, headers = {}) {
  return whileOpen(path, () => sendPost(path, JSON.stringify(body), "application/json", headers));
}

/**
 * Send a raw text body (for example an uploaded JSON export) without re-serializing it.
 *
 * @param {string} path Same-origin path such as `/api/reports/import/preview`.
 * @param {string} rawBody Exact payload text to submit.
 * @param {string} [contentType] MIME type header value.
 * @param {object} [headers] Further request headers, such as `X-Report-CSRF`.
 * @returns {Promise<*>} Parsed JSON answer.
 */
export async function postRaw(path, rawBody, contentType = "application/json", headers = {}) {
  return whileOpen(path, () => sendPost(path, rawBody, contentType, headers));
}

/**
 * Fetch one page of the protected report archive without touching the shared cache.
 *
 * @param {object} [params] Optional filters (`limit`, `cursor`, `symbol`, `venue`, `currency`, `identity_status`).
 * @returns {Promise<{items: object[], next_cursor: ?string}>} Paged history answer.
 */
export async function fetchReportHistory(params = {}) {
  return api(buildQuery("/api/reports", params));
}
