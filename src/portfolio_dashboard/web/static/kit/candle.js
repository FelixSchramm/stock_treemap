/**
 * Candlestick glyphs of the SVG kit, drawn inside the chart frame of `line.js`.
 *
 * The four price series of a `candle` panel carry the kinds `open`, `high`, `low` and `close`. A day that
 * closes at or above its open is hollow in the `up` colour, a lower close is filled in the `down` colour, so
 * the direction does not rely on colour alone. It compares both prices of one day, not the day before.
 */
import { svg } from "../js/dom.js";

/** German name of each price for the readout. */
export const OHLC_NAMES = { open: "Eröffnung", high: "Hoch", low: "Tief", close: "Schluss" };

/**
 * Find the four price series of a candle panel.
 *
 * @param {object[]} lines Series with their `kind`.
 * @returns {object[]} Open, high, low and close.
 * @throws {Error} For a panel without one of them.
 */
export function ohlcSeries(lines) {
  return Object.keys(OHLC_NAMES).map((kind) => {
    const series = lines.find((one) => one.kind === kind);
    if (!series) throw new Error(`Candle panel is missing series: ${kind}`);
    return series;
  });
}

/**
 * Draw one candle per day that has all four prices.
 *
 * @param {object[]} ohlc Result of `ohlcSeries`, with `times` and numbers or `null` in `y`.
 * @param {function(number): number} x Horizontal scale of the times.
 * @param {function(number): number} at Vertical scale of the prices.
 * @param {number} width Body width in px.
 * @returns {?Element[]} Wick and body per day, `null` for a day with a gap.
 */
export function candles(ohlc, x, at, width) {
  return ohlc[0].times.map((time, i) => {
    const prices = ohlc.map((one) => one.y[i]);
    if (prices.includes(null)) return null;
    const [open, high, low, close] = prices;
    const direction = close < open ? "down" : "up";
    const paint = `var(--finance-${direction})`;
    const center = x(time);
    const body = [at(open), at(close)];
    return svg(
      "g",
      { class: `candle ${direction}` },
      svg("line", { x1: center, x2: center, y1: at(high), y2: at(low), style: `stroke: ${paint}` }),
      svg("rect", {
        x: center - width / 2, y: Math.min(...body), width,
        height: Math.max(1, Math.abs(body[0] - body[1])), // a day without a move stays visible
        style: `fill: ${direction === "up" ? "var(--neutral-page)" : paint}; stroke: ${paint}`,
      }),
    );
  });
}
