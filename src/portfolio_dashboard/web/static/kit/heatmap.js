/**
 * Heatmap of the SVG kit: one cell per row and column with its stored text, coloured from the grey of
 * `zmid` towards red at `zmin` and green at `zmax`; values beyond that range keep the end colour.
 *
 * Every text comes from the server. A matrix with columns too narrow for them, such as twelve months on a
 * phone, is drawn with rows and columns swapped.
 */
import { el, svg } from "../js/dom.js";
import { tileColor } from "./treemap.js";

// Label size in px as in `line.js`; CHAR is the width of a digit in a wide sans-serif (DejaVu Sans).
const CHAR = 0.62 * 11;
const ROW = 28;
const HEAD = 18; // column labels

/** Cut a label to the characters that fit. */
function fit(text, chars) {
  return text.length > chars ? `${text.slice(0, Math.max(0, chars - 1)).trimEnd()}…` : text;
}

/** Characters of the longest text. */
function longest(texts) {
  return Math.max(0, ...texts.map((text) => text.length));
}

/**
 * Draw a stored heatmap panel with its readout line and colour legend.
 *
 * @param {object} chart A stored panel plus its accessible `label`: `heatmap` holds the numbers `z`
 *   (`null` is a gap), the range `zmin`, `zmid`, `zmax`, the `colorscale` token and the `colorbar_title`.
 *   `texts` is the server's `{columns, rows, cells: [[{text, readout}]], low, high}`.
 * @param {number} width Width in px.
 * @returns {Element[]} Readout line, axis titles if the panel has any, `<svg>` and legend.
 * @throws {Error} For a colour scale the kit does not know.
 */
export function render({
  heatmap: { z, zmin, zmax, zmid, colorscale, colorbar_title: title },
  texts: { columns, rows, cells, low, high }, x_title: xTitle, y_title: yTitle, label,
}, width) {
  if (colorscale !== "diverging_returns") throw new Error(`Unknown colour scale token: ${colorscale}`);
  let grid = cells.map((line, r) => line.map((cell, c) => ({ ...cell, value: z[r][c] })));
  let [across, down] = [columns, rows];
  const titles = [xTitle, yTitle];
  // Column of the row names, at most a third of the width.
  const side = () => Math.min(longest(down) * CHAR + 8, width / 3);
  const need = longest([...across, ...grid.flat().map((cell) => cell.text)]) * CHAR + 4;
  const swapped = (width - side()) / across.length < need && down.length < across.length;
  if (swapped) {
    grid = across.map((_, c) => grid.map((line) => line[c]));
    [across, down] = [down, across];
    titles.reverse();
  }
  const left = side();
  const size = (width - left) / across.length;
  const height = HEAD + ROW * down.length;

  const readout = el("p", { class: "chart-readout", "aria-live": "polite" });
  // The last column of the first row as stored, such as the newest month of the selected company.
  let selected = swapped ? [down.length - 1, 0] : [0, across.length - 1];

  /** Say one cell. */
  function read() {
    readout.replaceChildren(grid[selected[0]][selected[1]].readout);
  }

  /** Mark one cell, kept inside the matrix, and say it. */
  function select(row, column) {
    selected = [Math.min(Math.max(row, 0), down.length - 1), Math.min(Math.max(column, 0), across.length - 1)];
    nodes.flat().forEach((node) => node.removeAttribute("data-selected"));
    nodes[selected[0]][selected[1]].setAttribute("data-selected", "");
    read();
  }

  /** Step through the cells with the arrow keys. */
  function onkeydown(event) {
    const step = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] }[event.key];
    if (!step) return;
    event.preventDefault();
    select(selected[0] + step[0], selected[1] + step[1]);
  }

  // Share of the way from the midpoint to the end of the range; `tileColor` saturates beyond it.
  const share = (value) => (value === null ? null : (value - zmid) / ((value < zmid ? zmid - zmin : zmax - zmid) || 1));
  const nodes = grid.map((line, r) => line.map((cell, c) => {
    const [x, y] = [left + size * c, HEAD + ROW * r];
    const onpointer = () => select(r, c);
    return svg(
      "g",
      { class: "cell", onpointerdown: onpointer, onpointerenter: onpointer },
      svg("rect", { x, y, width: size, height: ROW, style: `fill: ${tileColor(share(cell.value), 1)}` }),
      svg("text", { x: x + size / 2, y: y + ROW / 2, "text-anchor": "middle", "dominant-baseline": "middle" }, cell.text),
    );
  }));

  read();
  const axes = [titles[1] && `Zeilen: ${titles[1]}`, titles[0] && `Spalten: ${titles[0]}`].filter(Boolean).join(" · ");
  return [
    readout,
    axes && el("p", { class: "note" }, axes),
    svg(
      "svg",
      {
        class: "heatmap", width, height, viewBox: `0 0 ${width} ${height}`, role: "group",
        "aria-label": label, tabindex: "0", onkeydown,
      },
      across.map((name, c) => svg(
        "text",
        { x: left + size * (c + 0.5), y: HEAD - 5, "text-anchor": "middle" },
        fit(name, Math.floor(size / CHAR)),
      )),
      down.map((name, r) => svg(
        "text",
        { x: left - 4, y: HEAD + ROW * (r + 0.5), "text-anchor": "end", "dominant-baseline": "middle" },
        fit(name, Math.floor((left - 4) / CHAR)),
      )),
      nodes,
    ),
    el(
      "div",
      { class: "treemap-legend", role: "group", "aria-label": "Farblegende der Heatmap" },
      title && el("span", null, title),
      el("span", null, low),
      el("span", { class: "treemap-scale" }),
      el("span", null, high),
    ),
  ].filter(Boolean); // replaceChildren() would write an empty entry as text
}
