/**
 * Volume profile of the SVG kit: one horizontal bar per price level beside the price series, on the price
 * axis of the chart frame of `line.js`.
 *
 * The levels are the table rows of a stored `hbar` panel. Their stored colours name the role of each level:
 * point of control (POC), value area around it and the rest.
 *
 * `shareBar` is the single bar of a named list, such as the concentration of Depot › Risiko.
 */
import { svg } from "../js/dom.js";

/**
 * Read the price levels of a stored `hbar` panel.
 *
 * @param {{value_column: string, lower_column: string, upper_column: string, colors: string[]}} hbar Column
 *   roles and one CI colour name per row.
 * @param {string[]} columns Column names of the rows.
 * @param {Array[]} rows One row per price level.
 * @returns {{low: number, high: number, value: number, color: string}[]} Levels in stored order.
 * @throws {Error} For a missing column, colours that do not match the rows, or a level without finite,
 *   ordered bounds and a volume of at least zero.
 */
export function profileLevels({ value_column: value, lower_column: lower, upper_column: upper, colors }, columns, rows) {
  const [volumeAt, lowAt, highAt] = [value, lower, upper].map((name) => columns.indexOf(name));
  if ([volumeAt, lowAt, highAt].includes(-1)) throw new Error("An hbar panel requires interval and value columns.");
  if (colors.length !== rows.length) throw new Error("Horizontal bar colours must match the details rows.");
  return rows.map((row, i) => {
    const level = { low: row[lowAt], high: row[highAt], value: row[volumeAt], color: colors[i] };
    if (![level.low, level.high, level.value].every(Number.isFinite) || level.low > level.high || level.value < 0) {
      throw new Error("Horizontal bar levels need finite, ordered bounds and a volume.");
    }
    return level;
  });
}

/**
 * Draw the bars and the two ends of their volume axis.
 *
 * @param {object[]} levels Result of `profileLevels`.
 * @param {object} frame Where to draw: `at` (price scale), `left` and `right` edge and `bottom` of the plot in
 *   px, the `unit` of the volume and `paint`, which turns a CI colour name into a CSS colour.
 * @returns {{bars: Element[], ticks: Element[]}} One bar per level and the axis labels.
 */
export function profileBars(levels, { at, left, right, bottom, unit, paint }) {
  const most = Math.max(...levels.map(({ value }) => value));
  const scale = (right - left) / (most || 1);
  const bars = levels.map(({ low, high, value, color }) => svg("rect", {
    class: "profile", x: left, y: at(high), width: value * scale,
    height: Math.max(1, at(low) - at(high) - 1), // 1 px keeps neighbouring levels apart
    style: `fill: ${paint(color)}`,
  }));
  const label = `${most.toLocaleString("de-DE", { notation: "compact" })} ${unit}`.trim();
  const ticks = [
    svg("text", { x: left, y: bottom + 13, "text-anchor": "start" }, "0"),
    svg("text", { x: right, y: bottom + 13, "text-anchor": "end" }, label),
  ];
  return { bars, ticks };
}

/**
 * Draw one bar across its container, without an axis; the text beside it says the figure.
 *
 * @param {number} length Filled share of the width in percent; the browser scales it with the page.
 * @param {boolean} outlined Whether to draw the outline only, for a negative figure.
 * @returns {Element} `<svg>`, hidden from screen readers since the text says the same.
 */
export function shareBar(length, outlined) {
  return svg(
    "svg",
    { class: "share-bar", width: "100%", height: 10, "aria-hidden": "true" },
    svg("rect", { x: 0, y: 1, width: `${length}%`, height: 8, class: outlined && "outlined" }),
  );
}
