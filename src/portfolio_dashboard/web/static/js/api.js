/**
 * JSON client of the Depot API with an in-memory ETag cache: an unchanged answer costs a body-less 304.
 */

// Every company and choice of the analysis tabs is a path of its own, so the oldest answers go.
const CACHE_LIMIT = 40;
const cache = new Map();

/** Name the reason the server gives for an error, else its HTTP status. */
function errorMessage(status, answer) {
  // FastAPI's own validation errors are lists, not a text for the user.
  const detail = answer?.detail;
  return typeof detail === "string" && detail.trim() ? detail : `Der Server meldet einen Fehler (HTTP ${status}).`;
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
export async function api(path, headers = {}) {
  const cached = cache.get(path);
  let response;
  try {
    response = await fetch(path, { headers: cached ? { ...headers, "If-None-Match": cached.etag } : headers });
  } catch (cause) {
    throw new Error("Der Server ist nicht erreichbar.", { cause });
  }
  // Parsed anew for every call, so a caller changing its copy cannot alter the cache.
  if (response.status === 304 && cached) return JSON.parse(cached.text);
  if (!response.ok) {
    const message = errorMessage(response.status, await response.json().catch(() => null));
    throw Object.assign(new Error(message), { status: response.status });
  }
  let text;
  let body;
  try {
    text = await response.text();
    body = JSON.parse(text);
  } catch (cause) {
    throw new Error("Die Antwort des Servers ist nicht lesbar.", { cause });
  }
  const etag = response.headers.get("ETag");
  cache.delete(path);
  if (etag) cache.set(path, { etag, text });
  if (cache.size > CACHE_LIMIT) cache.delete(cache.keys().next().value);
  return body;
}

/**
 * Send one JSON body.
 *
 * @param {string} path Same-origin path such as `/api/requests`.
 * @param {object} body Request body.
 * @param {object} [headers] Further request headers, such as a session capability.
 * @returns {Promise<*>} Parsed JSON answer.
 * @throws {Error} With a German message, for a refusal the reason the server gives; a refusal also carries
 *   `status` and `body`, which may name more than its text.
 */
export async function post(path, body, headers = {}) {
  let response;
  try {
    response = await fetch(path, {
      method: "POST", headers: { "Content-Type": "application/json", ...headers }, body: JSON.stringify(body),
    });
  } catch (cause) {
    throw new Error("Der Server ist nicht erreichbar.", { cause });
  }
  const answer = await response.json().catch(() => null);
  if (!response.ok) {
    throw Object.assign(new Error(errorMessage(response.status, answer)), { status: response.status, body: answer });
  }
  if (!answer) throw new Error("Die Antwort des Servers ist nicht lesbar.");
  return answer;
}
