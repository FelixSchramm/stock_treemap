/**
 * Status bar: the data stand of `/api/status`. The server words the text, including age and reason
 * of stale data.
 */
import { api } from "./api.js";

/**
 * Show the data stand once.
 *
 * @param {Element} node Text element of the status bar; gets the class `stale` for a warning.
 * @returns {Promise<void>} Settles after the request.
 */
export async function showStatus(node) {
  let message;
  let stale;
  try {
    ({ message, stale } = await api("/api/status"));
  } catch (error) {
    ({ message } = error);
    stale = true;
  }
  // Only a real change, so a screen reader does not announce the same stand every minute.
  if (node.textContent !== message) node.textContent = message;
  node.className = stale ? "stale" : "";
}

/**
 * Show the data stand now and refresh it regularly.
 *
 * @param {Element} node Text element as in `showStatus`.
 * @param {number} interval Milliseconds between two requests.
 * @returns {Promise<void>} Settles after the first request.
 */
export function watchStatus(node, interval = 60_000) {
  setInterval(() => showStatus(node), interval);
  return showStatus(node);
}
