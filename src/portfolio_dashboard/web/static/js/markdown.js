/**
 * The Markdown of `handbook.md` (headings, paragraphs, lists, tables, code, emphasis, links and pictures)
 * as DOM nodes built with `el()`, so nothing is ever parsed as HTML. `math.js` sets the formulas; lists
 * are not nested.
 */
import { el } from "./dom.js";
import { displayFormula, inlineFormula } from "./math.js";

// Escaped punctuation, code, inline formula, link, strong and emphasis; whichever starts first wins.
const INLINE =
  /\\([!-\/:-@\[-`{-~])|`([^`]+)`|\$([^$]+)\$|\[((?:`[^`]*`|[^\]])+)\]\(([^)\s]+)\)|\*\*((?:\\.|[^\\])+?)\*\*|\*(?![\s*])((?:\\.|[^*\\])+?)(?<!\s)\*/g;
// "```" or a line with "$$" alone.
const FENCE = /^(```|\$\$(?=\s*$))/;
const HEADING = /^(#{1,6}) +(.+)$/;
const ITEM = /^ {0,3}([-*]|\d+\.) +(.+)$/;
const IMAGE = /^!\[([^\]]*)\]\(([^)\s]+)\)$/;
const SEPARATOR = /^\|(?=.*-)[ :|-]+$/; // "| --- | --- |" below the header row

/** Build a link. "#anchor" names a handbook section, which is a route here; the rest opens beside the app. */
function link(label, target) {
  return target.startsWith("#")
    ? el("a", { href: `#/handbuch/${target.slice(1)}` }, inline(label))
    : el("a", { href: target, target: "_blank", rel: "noopener" }, inline(label));
}

/** Build the text and elements of one line. */
function inline(text) {
  const nodes = [];
  let end = 0;
  for (const match of text.matchAll(INLINE)) {
    const [found, escaped, code, formula, label, target, strong, emphasis] = match;
    nodes.push(text.slice(end, match.index));
    end = match.index + found.length;
    if (escaped !== undefined) nodes.push(escaped);
    else if (target !== undefined) nodes.push(link(label, target));
    else if (strong !== undefined) nodes.push(el("strong", null, inline(strong)));
    else if (emphasis !== undefined) nodes.push(el("em", null, inline(emphasis)));
    else if (formula !== undefined) nodes.push(inlineFormula(formula));
    else nodes.push(el("code", null, code));
  }
  nodes.push(text.slice(end));
  return nodes.filter((node) => node !== "");
}

/** Build a table from its lines; it scrolls sideways where it does not fit. */
function table(lines) {
  const cells = (line) => line.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map((cell) => cell.trim());
  const [head, ...rows] = lines.filter((line, index) => index !== 1 || !SEPARATOR.test(line.trim())).map(cells);
  return el(
    "div",
    // Focusable, so a keyboard user can scroll to the columns off screen.
    { class: "table-scroll md-table", role: "region", "aria-label": "Tabelle", tabindex: "0" },
    el(
      "table",
      null,
      el("thead", null, el("tr", null, head.map((cell) => el("th", { scope: "col" }, inline(cell))))),
      el("tbody", null, rows.map((row) => el("tr", null, row.map((cell) => el("td", null, inline(cell)))))),
    ),
  );
}

/** Tell whether a line cannot continue a paragraph. */
function endsParagraph(line) {
  return !line.trim() || line.startsWith("|") || [FENCE, HEADING, ITEM, IMAGE].some((block) => block.test(line));
}

/**
 * Render Markdown.
 *
 * @param {string} text Markdown of one section.
 * @returns {Element[]} Block elements in document order.
 */
export function markdown(text) {
  const lines = text.split("\n");
  const nodes = [];
  let at = 0;
  /** Consume the following lines as long as `belongs` accepts them. */
  const take = (belongs) => {
    const start = at;
    while (at < lines.length && belongs(lines[at])) at += 1;
    return lines.slice(start, at);
  };
  while (at < lines.length) {
    const line = lines[at];
    const fence = FENCE.exec(line)?.[1];
    const heading = HEADING.exec(line);
    const image = IMAGE.exec(line);
    const item = ITEM.exec(line);
    if (!line.trim()) {
      at += 1;
    } else if (fence) {
      at += 1;
      const body = take((next) => !next.startsWith(fence));
      at += 1; // the closing fence
      const source = body.join("\n");
      nodes.push(fence === "$$" ? displayFormula(source) : el("pre", null, el("code", null, source)));
    } else if (heading) {
      at += 1;
      nodes.push(el(`h${heading[1].length}`, null, inline(heading[2])));
    } else if (image) {
      at += 1;
      nodes.push(el("img", { src: image[2], alt: image[1] }));
    } else if (line.startsWith("|")) {
      nodes.push(table(take((next) => next.startsWith("|"))));
    } else if (item) {
      const entries = [];
      for (const next of take((one) => ITEM.test(one) || /^\s+\S/.test(one))) {
        const entry = ITEM.exec(next);
        if (entry) entries.push(entry[2]);
        else entries[entries.length - 1] += ` ${next.trim()}`; // a wrapped entry
      }
      const tag = /\d/.test(item[1]) ? "ol" : "ul";
      nodes.push(el(tag, null, entries.map((entry) => el("li", null, inline(entry)))));
    } else {
      nodes.push(el("p", null, inline(take((next) => !endsParagraph(next)).join(" "))));
    }
  }
  return nodes;
}
