/**
 * Term help: the mark on a label and the one small field with its explanation from the handbook chapter
 * "Begriffe kurz erklärt" (`GET /api/handbook/terms`). The reason of an "n. v." opens in the same field.
 *
 * The field is a native `popover="auto"`. Light dismiss by touch is unreliable on iOS (WebKit bug 267688), so a
 * tap outside is caught here as well, and neither it nor its click reaches the page: the first tap only closes.
 */
import { api } from "./api.js";
import { el } from "./dom.js";
import { markdown } from "./markdown.js";

const FIELD_ID = "term-field";
const SEEN_KEY = "term-seen"; // localStorage: a field has been opened, so the hint line can go
const MARGIN = 16; // to the screen edges
const GAP = 8; // to the tile
const SCROLL_LIMIT = 24;

let terms = null;
let field = null;
let mark = null; // button of the open field
let start; // where `mark` stood when the field opened
let swallow = false; // the click of the tap that closed the field is still to come

/**
 * Load the terms once and keep them; a failed request is tried again by the next call.
 *
 * @returns {Promise<object>} Title, text and detail anchor per term anchor.
 */
export function loadTerms() {
  terms ??= api("/api/handbook/terms").catch((error) => {
    terms = null;
    throw error;
  });
  return terms;
}

/**
 * Place the field: below the tile, so the explained value stays visible; above if only there it fits or has
 * more room.
 *
 * @param {{left: number}} label Rectangle of the tapped label.
 * @param {{top: number, bottom: number}} tile Rectangle of the whole tile.
 * @param {{width: number, height: number}} size Size the field wants.
 * @param {{width: number, height: number}} screen Size of the visible page.
 * @returns {{left: number, top: number, maxHeight: number}} Position and height in pixels.
 */
export function fieldPosition(label, tile, size, screen) {
  const left = Math.max(MARGIN, Math.min(label.left, screen.width - MARGIN - size.width));
  const below = screen.height - MARGIN - GAP - tile.bottom;
  const above = tile.top - GAP - MARGIN;
  const under = size.height <= below || (size.height > above && below >= above);
  const height = Math.min(size.height, under ? below : above);
  return { left, top: under ? tile.bottom + GAP : tile.top - GAP - height, maxHeight: height };
}

/** Close the field; nothing happens when none is open. */
export function closeTerm() {
  if (mark) field.hidePopover();
}

/**
 * Build the hint line that explains the marks; it is gone once a field has been opened.
 *
 * @returns {?Element} Line, or null.
 */
export function termHint() {
  try {
    if (localStorage.getItem(SEEN_KEY)) return null;
  } catch {
    // Storage blocked: the line stays.
  }
  return el("p", { class: "note" }, "Gepunktet unterstrichen: antippen für eine kurze Erklärung.");
}

/** Remember that the marks are known. */
function rememberSeen() {
  try {
    localStorage.setItem(SEEN_KEY, "1");
  } catch {
    // Storage blocked: the hint line stays.
  }
}

/** Create the one field and the listeners that close it; nothing runs before the first tap on a mark. */
function createField() {
  const node = el("div", {
    id: FIELD_ID, class: "term-field", popover: "auto", role: "dialog", "aria-labelledby": "term-title",
    tabindex: "-1",
  });
  // New data or another choice can replace the part of the page the mark stands in.
  new MutationObserver(() => {
    if (mark && !mark.isConnected) closeTerm();
  }).observe(document.body, { childList: true, subtree: true });
  // Not "toggle": it fires later, when the field of another mark may be open already.
  node.addEventListener("beforetoggle", (event) => {
    if (event.newState !== "closed") return;
    mark.setAttribute("aria-expanded", "false");
    mark = null;
  });
  document.addEventListener("pointerdown", (event) => {
    swallow = false;
    // Another mark switches directly, the same one closes: both is done by its click.
    if (!mark || node.contains(event.target) || event.target.closest(".term")) return;
    closeTerm();
    swallow = true;
    // Charts and selects react to the pointer itself, before there is a click.
    event.preventDefault();
    event.stopPropagation();
  }, true);
  // The tap became a swipe, so no click follows.
  document.addEventListener("pointercancel", () => { swallow = false; }, true);
  document.addEventListener("click", (event) => {
    if (!swallow) return;
    swallow = false;
    event.preventDefault();
    event.stopPropagation();
  }, true);
  document.addEventListener("keydown", (event) => {
    swallow = false;
    if (event.key !== "Escape" || !mark) return;
    // Without this Escape would close the sheet below as well.
    event.preventDefault();
    const button = mark;
    closeTerm();
    button.focus();
  }, true);
  // Captured, so it covers the page, the sheet and a table: what counts is how far the label moved.
  document.addEventListener("scroll", () => {
    if (!mark) return;
    const { top, left } = mark.getBoundingClientRect();
    if (Math.abs(top - start.top) > SCROLL_LIMIT || Math.abs(left - start.left) > SCROLL_LIMIT) closeTerm();
  }, true);
  return node;
}

/** Replace the content of the open field and place it anew. */
function show(title, ...content) {
  field.replaceChildren(el("h3", { id: "term-title" }, title), ...content.filter(Boolean));
  // Measured without the limit of the content before.
  field.style.maxHeight = "";
  const { left, top, maxHeight } = fieldPosition(
    mark.getBoundingClientRect(),
    // In a table the field goes below the whole heading cell, at an input below the input.
    (mark.closest(".kpi") ?? mark.closest(".field") ?? mark.closest("th") ?? mark).getBoundingClientRect(),
    field.getBoundingClientRect(),
    { width: document.documentElement.clientWidth, height: innerHeight },
  );
  Object.assign(field.style, { left: `${left}px`, top: `${top}px`, maxHeight: `${maxHeight}px` });
}

/** Open the field next to one mark; `show()` fills it. */
function openField(button) {
  field ??= createField();
  // An open modal dialog makes everything outside it inert, so the field has to live in there.
  const host = button.closest("dialog") ?? document.body;
  host.append(field);
  if (host !== document.body) host.addEventListener("close", closeTerm);
  mark = button;
  start = button.getBoundingClientRect();
  button.setAttribute("aria-expanded", "true");
  field.showPopover();
  rememberSeen();
}

/** Open the field for one term and fill it as soon as the terms are there. */
async function openTerm(button, label, anchor, detail) {
  openField(button);
  show(label, el("p", { class: "note" }, "Erklärung wird geladen …"));
  let content;
  try {
    const term = (await loadTerms())[anchor];
    if (!term) {
      terms = null; // kept from before an update
      throw new Error("Für diesen Begriff gibt es keine Erklärung.");
    }
    content = [
      term.title,
      // Markdown, as a text may link further sections of the handbook.
      ...markdown(term.text),
      detail && el("p", { class: "note" }, detail),
      el("a", { href: `#/handbuch/${term.detail}` }, "Mehr im Handbuch"),
    ];
  } catch (error) {
    content = [label, el("p", null, error.message)];
  }
  // Closed or switched while the terms were on their way.
  if (mark === button) show(...content);
}

/**
 * Build a mark: a button that opens the field and closes it on a second tap.
 *
 * @param {string} label Visible text.
 * @param {function(Element): void} open Opens the field next to the button and fills it.
 * @returns {Element} Button.
 */
function markButton(label, open) {
  const button = el("button", {
    type: "button",
    class: "term",
    // Keeps the browser's light dismiss off a tap on a mark; its own toggle is cancelled below.
    popovertarget: FIELD_ID,
    "aria-expanded": "false",
    onclick: (event) => {
      event.preventDefault();
      const again = mark === button;
      closeTerm();
      if (again) return;
      open(button);
      // A click without a pointer comes from the keyboard: the field, or its link, is the next stop.
      if (event.detail === 0) field.focus();
    },
  }, label);
  return button;
}

/**
 * Build the mark of a term: the label itself as a button.
 *
 * @param {string} label Visible text.
 * @param {string} anchor Term anchor in the handbook.
 * @param {string} [detail] Muted line below the explanation, such as the full name behind a figure.
 * @returns {Element} Button that opens and closes the field.
 */
export function termButton(label, anchor, detail) {
  return markButton(label, (button) => openTerm(button, label, anchor, detail));
}

/**
 * Build a section heading; with a term its text is the mark.
 *
 * @param {string} tag Heading element, `h2` or `h3`.
 * @param {string} label Visible text.
 * @param {string} [anchor] Term anchor in the handbook.
 * @returns {Element} Heading.
 */
export function termHeading(tag, label, anchor) {
  return el(tag, null, anchor ? termButton(label, anchor) : label);
}

/**
 * Build a mark whose explanation the view already holds, without a way into the handbook.
 *
 * @param {string} label Visible text.
 * @param {string} title Heading of the field.
 * @param {string} text Explanation.
 * @returns {Element} Button that opens and closes the field.
 */
export function textButton(label, title, text) {
  return markButton(label, (button) => {
    openField(button);
    show(title, el("p", null, text));
  });
}

/**
 * Build the mark of a value without a figure: the text itself, mostly "n. v.", as a button.
 *
 * @param {string} display Visible text.
 * @param {string} reason Cause given by the server.
 * @returns {Element} Button that opens and closes the field with the reason.
 */
export function reasonButton(display, reason) {
  return textButton(display, "Warum „n. v.“?", reason);
}
