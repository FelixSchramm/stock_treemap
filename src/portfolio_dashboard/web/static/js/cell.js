/**
 * Value cell `{display, value, tone, reason}` of a view model; `display` is final text from the server.
 */
import { el } from "./dom.js";
import { reasonButton } from "./term.js";

/**
 * Render one value cell.
 *
 * A cell with a reason ("n. v.") is a button that opens the reason in the field of the term help. A text
 * that names its reason itself needs none.
 *
 * @param {{display: string, tone: string, reason: (string|undefined)}} data Cell from the server.
 * @returns {Element} Node with the classes `cell` and `tone-<tone>`.
 */
export function renderCell({ display, tone, reason }) {
  const marked = reason && !display.includes(reason);
  return el("span", { class: `cell tone-${tone}` }, marked ? reasonButton(display, reason) : display);
}
