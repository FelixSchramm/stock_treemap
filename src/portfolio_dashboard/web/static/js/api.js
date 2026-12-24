/**
 * JSON client of the Depot API with an in-memory ETag cache: an unchanged answer costs a body-less 304.
 */

const cache = new Map();

/**
 * Fetch one API path.
 *
 * @param {string} path Same-origin path such as `/api/status`.
 * @returns {Promise<*>} Parsed JSON body; the cached one when the server answers `304`.
 * @throws {Error} With a German message when the server is unreachable, reports an error or sends an
 *   unreadable body.
 */
export async function api(path) {
  const cached = cache.get(path);
  let response;
  try {
    response = await fetch(path, { headers: cached ? { "If-None-Match": cached.etag } : {} });
  } catch (cause) {
    throw new Error("Der Server ist nicht erreichbar.", { cause });
  }
  // Parsed anew for every call, so a caller changing its copy cannot alter the cache.
  if (response.status === 304 && cached) return JSON.parse(cached.text);
  if (!response.ok) throw new Error(`Der Server meldet einen Fehler (HTTP ${response.status}).`);
  let text;
  let body;
  try {
    text = await response.text();
    body = JSON.parse(text);
  } catch (cause) {
    throw new Error("Die Antwort des Servers ist nicht lesbar.", { cause });
  }
  const etag = response.headers.get("ETag");
  if (etag) cache.set(path, { etag, text });
  else cache.delete(path);
  return body;
}

/**
 * Send one JSON body.
 *
 * @param {string} path Same-origin path such as `/api/requests`.
 * @param {object} body Request body.
 * @returns {Promise<*>} Parsed JSON answer.
 * @throws {Error} With a German message, for a refusal the reason the server gives; a refusal also carries
 *   `status` and `body`, which may name more than its text.
 */
export async function post(path, body) {
  let response;
  try {
    response = await fetch(path, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
  } catch (cause) {
    throw new Error("Der Server ist nicht erreichbar.", { cause });
  }
  const answer = await response.json().catch(() => null);
  if (!response.ok) {
    // FastAPI's own validation errors are lists, not a text for the user.
    const message =
      typeof answer?.detail === "string" ? answer.detail : `Der Server meldet einen Fehler (HTTP ${response.status}).`;
    throw Object.assign(new Error(message), { status: response.status, body: answer });
  }
  if (!answer) throw new Error("Die Antwort des Servers ist nicht lesbar.");
  return answer;
}
