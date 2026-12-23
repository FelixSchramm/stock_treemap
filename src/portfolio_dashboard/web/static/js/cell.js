/**
 * Value cell `{display, value, tone, reason}` of a view model; `display` is final text from the server.
 */
import { el } from "./dom.js";

/**
 * Render one value cell.
 *
 * A cell with a reason ("n. v.") is a `<details>` element: the reason is its hover `title` and opens
 * as visible text on tap, without a script.
 *
 * @param {{display: string, tone: string, reason: (string|undefined)}} data Cell from the server.
 * @returns {Element} Node with the classes `cell` and `tone-<tone>`.
 */
export function renderCell({ display, tone, reason }) {
  const attrs = { class: `cell tone-${tone}` };
  if (!reason) return el("span", attrs, display);
  return el(
    "details",
    { ...attrs, title: reason },
    el("summary", null, display),
    el("span", { class: "cell-reason" }, reason),
  );
}
