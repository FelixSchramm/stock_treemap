/**
 * Treemap of the SVG kit: squarified layout, colour scale, drawing and legend.
 *
 * Colours are the CI tokens of `tokens.css`, mixed by the browser, so they follow the theme and equal
 * `treemap.color_for` of the Streamlit app.
 */
import { el, svg } from "../js/dom.js";

// Tile text in px. CHAR is the width per character of a percentage in a wide sans-serif (DejaVu Sans),
// so a tile never cuts off part of a number; an unusually wide name is clipped by its tile.
const FONT = 12;
const MAX_FONT = 32;
const EM = 0.62; // CHAR of a font size of 1 px
const CHAR = EM * FONT;
const LINE = 15;
const PAD = 5;
// A tile too small for its percentage shows its name in this size, if some letters of it fit.
const SMALL_FONT = 10;
const SMALL_PAD = 3;
const MIN_LETTERS = 4;

/**
 * Arrange items as a squarified treemap (Bruls, Huizing, van Wijk 2000): rows along the shorter side
 * of the free area, each filled as long as its worst aspect ratio does not get worse.
 *
 * @param {{value: number}[]} items Items with a positive `value`, in any order.
 * @param {number} width Width of the area.
 * @param {number} height Height of the area.
 * @returns {{x: number, y: number, width: number, height: number}[]} One rectangle per item, in the
 *   order of `items`; areas are proportional to the values and fill the whole area.
 */
export function layout(items, width, height) {
  const total = items.reduce((sum, item) => sum + item.value, 0);
  const area = (index) => (items[index].value / total) * width * height;
  const order = items.map((_, index) => index).sort((a, b) => items[b].value - items[a].value);
  const boxes = [];
  const free = { x: 0, y: 0, width, height };
  for (let start = 0, end; start < order.length; start = end) {
    const side = Math.min(free.width, free.height);
    const largest = area(order[start]);
    // Sorted by size, so the first item of a row is its largest and the last one its smallest.
    const worst = (sum, smallest) => Math.max((side ** 2 * largest) / sum ** 2, sum ** 2 / (side ** 2 * smallest));
    let sum = largest;
    for (end = start + 1; end < order.length; end += 1) {
      const next = area(order[end]);
      if (worst(sum + next, next) > worst(sum, area(order[end - 1]))) break;
      sum += next;
    }
    const upright = free.width > free.height;
    const depth = sum / side;
    let offset = 0;
    for (const index of order.slice(start, end)) {
      const length = area(index) / depth;
      boxes[index] = upright
        ? { x: free.x, y: free.y + offset, width: depth, height: length }
        : { x: free.x + offset, y: free.y, width: length, height: depth };
      offset += length;
    }
    if (upright) {
      free.x += depth;
      free.width -= depth;
    } else {
      free.y += depth;
      free.height -= depth;
    }
  }
  return boxes;
}

/**
 * Colour of one tile: grey at zero, towards the red or green end of the scale, grey without a value.
 *
 * @param {?number} percent Shown percentage; beyond `scale` it gets the end colour.
 * @param {number} scale Positive percentage at which both ends of the scale lie.
 * @returns {string} CSS colour.
 */
export function tileColor(percent, scale) {
  if (percent === null) return "var(--diverging-missing)";
  const share = Math.min(Math.abs(percent) / scale, 1) * 100;
  const end = percent < 0 ? 1 : 9;
  return `color-mix(in srgb, var(--diverging-returns-${end}) ${share}%, var(--diverging-returns-5))`;
}

/**
 * Font size of one line of a tile: follows the side of a square of its area, so the largest positions
 * are read first, but only as far as the line and all `count` lines fit. Percentages are about equally
 * long, so their size compares positions; a long name shrinks on its own.
 *
 * @param {string} line Text of the line.
 * @param {number} count Number of lines in the tile.
 * @param {{width: number, height: number}} box Size of the tile.
 * @returns {number} Font size in px, from `FONT` to `MAX_FONT`.
 */
export function lineFont(line, count, { width, height }) {
  const size = Math.min(
    Math.sqrt(width * height) / 10, (width - 4 * PAD) / (EM * line.length), height / (2 * count), MAX_FONT,
  );
  return Math.max(Math.floor(size), FONT);
}

/**
 * Draw one tile: name and percentage when the whole percentage fits, the tag only below them. A smaller tile
 * shows only its name, cut if needed, because a cut percentage would be a wrong number.
 */
function drawTile({ name, percent, tag, tooltip, onclick, href }, box, scale) {
  const chars = Math.floor((box.width - 2 * PAD) / CHAR);
  const fit = (line, most = chars) => (line.length > most ? `${line.slice(0, most - 1).trimEnd()}…` : line);
  const labelled = percent.display.length <= chars && box.height >= 2 * (LINE + PAD);
  const letters = Math.floor((box.width - 2 * SMALL_PAD) / (EM * SMALL_FONT));
  const named = !labelled && letters >= MIN_LETTERS && box.height >= 2 * SMALL_FONT;
  const lines = [name, percent.display, ...(tag && box.height >= 3 * LINE + PAD ? [tag] : [])];
  const sizes = lines.map((line) => lineFont(line, lines.length, box));
  const inset = (PAD * sizes[1]) / FONT; // grows with the percentage
  let y = 0;
  const onkeydown = onclick && ((event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    event.preventDefault(); // Space would scroll the page
    onclick();
  });
  // A nested <svg> clips its content, which <g> would not.
  const tile = svg(
    "svg",
    // A tile that opens something is a button, for the keyboard too.
    { ...box, role: onclick ? "button" : "img", tabindex: onclick && "0", onclick, onkeydown },
    svg("title", null, tooltip.join("\n")),
    svg("rect", { width: "100%", height: "100%", style: `fill: ${tileColor(percent.value, scale)}` }),
    labelled && lines.map((line, index) => {
      y += (LINE * sizes[index]) / FONT;
      return svg(
        "text",
        { x: inset, y, "font-size": sizes[index], "font-weight": index === 0 && 700 },
        index === 1 ? line : fit(line),
      );
    }),
    named && svg(
      "text",
      { x: SMALL_PAD, y: SMALL_PAD + SMALL_FONT, "font-size": SMALL_FONT, "font-weight": 700 }, fit(name, letters),
    ),
  );
  // A tile that leads to another view is a real link, so keyboard and router treat it as one.
  return href ? svg("a", { href }, tile) : tile;
}

/**
 * Draw a treemap.
 *
 * @param {{value: number, name: string, percent: {display: string, value: ?number}, tag: (?string|undefined),
 *   tooltip: string[], onclick: (function(): void|undefined), href: (?string|undefined)}[]} tiles Tiles with a
 *   positive `value` for the size, the value cell for text and colour, an optional third line, tooltip lines
 *   and, for a tile to tap, what it opens (`onclick`) or where it leads (`href`).
 * @param {number} width Width in px.
 * @param {number} height Height in px.
 * @param {number} scale Positive percentage at which the colour scale ends.
 * @param {string} label Accessible name of the map.
 * @returns {Element} `<svg>` of exactly that size.
 */
export function render(tiles, width, height, scale, label) {
  const boxes = layout(tiles, width, height);
  return svg(
    "svg",
    { width, height, viewBox: `0 0 ${width} ${height}`, "font-size": FONT, role: "group", "aria-label": label },
    tiles.map((tile, index) => drawTile(tile, boxes[index], scale)),
  );
}

/**
 * Draw the legend of the colour scale.
 *
 * @param {{low: {display: string}, high: {display: string}}} scale Value cells of both ends.
 * @returns {Element} Legend with both ends and the grey of a missing value.
 */
export function legend({ low, high }) {
  return el(
    "div",
    { class: "treemap-legend", role: "group", "aria-label": "Farblegende der Treemap" },
    el("span", null, "Verlust"),
    el("span", null, low.display),
    el("span", { class: "treemap-scale" }),
    el("span", null, high.display),
    el("span", null, "Gewinn"),
    el("span", { class: "treemap-missing" }, "n. v. (keine Kennzahl)"),
  );
}
