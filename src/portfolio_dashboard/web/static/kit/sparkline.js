/**
 * Sparkline of the SVG kit: one line over evenly spaced points, without axes or readout. It stretches
 * to the width of its container, so it needs no redraw, and takes the text colour of its container.
 */
import { svg } from "../js/dom.js";

const WIDTH = 100;
const HEIGHT = 32;
const PAD = 2; // keeps the stroke inside the top and bottom edge

/**
 * Draw one sparkline, or one bar per value from the zero line.
 *
 * @param {number[]} values Values, oldest first.
 * @param {string} label Accessible name.
 * @param {boolean} bars Whether to draw bars, for a few separate periods.
 * @returns {?Element} `<svg>`, or `null` with fewer than two values.
 */
export function sparkline(values, label, bars = false) {
  if (values.length < 2) return null;
  const low = Math.min(...values, ...(bars ? [0] : []));
  const range = Math.max(...values, ...(bars ? [0] : [])) - low;
  const place = (value) => (range ? HEIGHT - PAD - ((value - low) / range) * (HEIGHT - 2 * PAD) : HEIGHT / 2);
  const step = WIDTH / values.length;
  return svg(
    "svg",
    {
      class: "sparkline", viewBox: `0 0 ${WIDTH} ${HEIGHT}`, preserveAspectRatio: "none",
      role: "img", "aria-label": label,
    },
    bars
      ? values.map((value, i) => svg("rect", {
        x: (i + 0.15) * step, y: Math.min(place(value), place(0)),
        width: 0.7 * step, height: Math.abs(place(value) - place(0)),
      }))
      // Without it the stretched drawing would stretch the stroke too.
      : svg("polyline", {
        points: values.map((value, i) => `${(i / (values.length - 1)) * WIDTH},${place(value)}`).join(" "),
        "vector-effect": "non-scaling-stroke",
      }),
  );
}
