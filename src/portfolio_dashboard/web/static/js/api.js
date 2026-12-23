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
  if (response.status === 304 && cached) return cached.body;
  if (!response.ok) throw new Error(`Der Server meldet einen Fehler (HTTP ${response.status}).`);
  let body;
  try {
    body = await response.json();
  } catch (cause) {
    throw new Error("Die Antwort des Servers ist nicht lesbar.", { cause });
  }
  const etag = response.headers.get("ETag");
  if (etag) cache.set(path, { etag, body });
  else cache.delete(path);
  return body;
}
