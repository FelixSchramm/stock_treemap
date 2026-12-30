/**
 * Status bar: the data stand of `/api/status`. The server words the text, including age and reason
 * of stale data, plus optional per-area source ages.
 */
import { api } from "./api.js";
import { el } from "./dom.js";

/**
 * Show the data stand once.
 *
 * @param {Element} node Text element of the status bar; gets the class `stale` for a warning.
 * @param {?Element} detailsNode Optional `<details>` element holding per-area data-age lines.
 * @returns {Promise<void>} Settles after the request.
 */
export async function showStatus(node, detailsNode = null) {
  let message;
  let stale;
  let areaLines = [];
  try {
    const body = await api("/api/status");
    ({ message, stale } = body);
    if (Array.isArray(body.area_lines)) areaLines = body.area_lines;
  } catch (error) {
    ({ message } = error);
    stale = true;
  }
  // Only a real change, so a screen reader does not announce the same stand every minute.
  if (node.textContent !== message) node.textContent = message;
  node.className = stale ? "stale" : "";
  if (detailsNode) {
    const list = detailsNode.querySelector("ul");
    if (areaLines.length && list) {
      const signature = areaLines.join("\n");
      if (list.dataset?.signature !== signature) {
        list.replaceChildren(...areaLines.map((line) => el("li", null, line)));
        if (list.dataset) list.dataset.signature = signature;
      }
      detailsNode.hidden = false;
    } else {
      detailsNode.hidden = true;
      detailsNode.open = false;
      if (list) {
        list.replaceChildren();
        if (list.dataset) list.dataset.signature = "";
      }
    }
  }
}

/**
 * Show the data stand now and refresh it regularly.
 *
 * @param {Element} node Text element as in `showStatus`.
 * @param {number} interval Milliseconds between two requests.
 * @param {?Element} detailsNode Optional `<details>` element as in `showStatus`.
 * @returns {Promise<void>} Settles after the first request.
 */
export function watchStatus(node, interval = 60_000, detailsNode = null) {
  setInterval(() => showStatus(node, detailsNode), interval);
  return showStatus(node, detailsNode);
}
