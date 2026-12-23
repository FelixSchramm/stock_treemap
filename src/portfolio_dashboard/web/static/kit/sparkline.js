/**
 * Sparkline of the SVG kit: one line over evenly spaced points, without axes or readout. It stretches
 * to the width of its container, so it needs no redraw, and takes the text colour of its container.
 */
import { svg } from "../js/dom.js";

const WIDTH = 100;
const HEIGHT = 32;
const PAD = 2; // keeps the stroke inside the top and bottom edge

/**
 * Draw one sparkline.
 *
 * @param {number[]} values Values, oldest first.
 * @param {string} label Accessible name.
 * @returns {?Element} `<svg>`, or `null` with fewer than two values.
 */
export function sparkline(values, label) {
  if (values.length < 2) return null;
  const low = Math.min(...values);
  const range = Math.max(...values) - low;
  const points = values.map((value, i) => {
    const y = range ? HEIGHT - PAD - ((value - low) / range) * (HEIGHT - 2 * PAD) : HEIGHT / 2;
    return `${(i / (values.length - 1)) * WIDTH},${y}`;
  });
  return svg(
    "svg",
    {
      class: "sparkline", viewBox: `0 0 ${WIDTH} ${HEIGHT}`, preserveAspectRatio: "none",
      role: "img", "aria-label": label,
    },
    // Without it the stretched drawing would stretch the stroke too.
    svg("polyline", { points: points.join(" "), "vector-effect": "non-scaling-stroke" }),
  );
}
