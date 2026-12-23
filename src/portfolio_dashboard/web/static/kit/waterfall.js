/**
 * Waterfall of the SVG kit: the floating bars of a running total, drawn inside the chart frame of `line.js`.
 *
 * As in Streamlit's chart, an `absolute` step sets the total, a `relative` step moves it and a `total` step
 * shows it. A relative bar has the `up` or `down` colour, the two others a third colour of their own.
 */

/**
 * Turn stored steps into one bar series over their labels.
 *
 * @param {{label: string, value: ?number, measure: string, text: string}[]} steps Steps in stored order.
 * @returns {object[]} One series; the bar of a step is `null` once the total is unknown.
 */
export function waterfallSeries(steps) {
  let total = 0;
  const bars = steps.map(({ value, measure, text }) => {
    const relative = measure === "relative";
    const base = relative ? total : 0;
    if (measure === "absolute") total = value;
    else if (relative) total = total === null || value === null ? null : total + value;
    if (total === null) return null;
    return { base, end: total, color: relative ? (value < 0 ? "down" : "up") : "categorical:2", text };
  });
  return [{ name: "", kind: "waterfall", x: steps.map(({ label }) => label), y: steps.map(({ value }) => value), bars }];
}
