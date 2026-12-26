/**
 * Cartesian charts of the SVG kit: lines, points, bars and stacks with shared axes,
 * overlays and a readout for tap, hover and the arrow keys. Candles (`candle.js`), the
 * volume profile (`hbar.js`) and the waterfall (`waterfall.js`) are drawn inside the same frame.
 *
 * The input has the shape of a stored panel (`exploration/theme_data.py`): `series` with x values and
 * numbers (`null` is a gap), `overlays` of the kinds `hline`, `zone`, `band` and `marker`, and
 * `pane_heights`. Colour names are the CI names stored there, drawn with the variables of
 * `tokens.css`, so they follow the theme. Overlays other than a band sit on the y axis of the first pane.
 */
import { el, svg } from "../js/dom.js";
import { candles, OHLC_NAMES, ohlcSeries } from "./candle.js";
import { profileBars, profileLevels } from "./hbar.js";
import { waterfallSeries } from "./waterfall.js";

// Label size in px; CHAR is the width of a digit in a wide sans-serif (DejaVu Sans).
const CHAR = 0.62 * 11;
const LINE = 11; // height of a label
const CAPITAL = 0.7 * 11; // width of a capital letter, for names a provider writes in capitals
const TOP = 8;
const BOTTOM = 18; // date labels
const GAP = 12; // between two panes, and between the price series and a volume profile
const PRICE_SHARE = 0.62; // width of the price series beside a volume profile, as in Streamlit
const PANE_HEIGHTS = [0.75, 0.25];
const DAY = 86400000;
const MONTHS = ["Jan", "Feb", "Mär", "Apr", "Mai", "Jun", "Jul", "Aug", "Sep", "Okt", "Nov", "Dez"];
export const DASHES = { solid: null, dot: "2 4", dash: "6 4", dashdot: "6 4 2 4" };
const TOKENS = {
  up: "--finance-up",
  down: "--finance-down",
  neutral: "--neutral-ink",
  secondary: "--neutral-ink-secondary",
  axis: "--neutral-axis",
};

/**
 * CSS colour of a CI colour name.
 *
 * @param {?string} name `categorical:<i>`, `up`, `down`, `neutral`, `secondary` or `axis`.
 * @param {number} position Palette slot of a series without a name.
 * @returns {string} CSS variable.
 */
export function color(name, position = 0) {
  const slot = /^categorical:(\d+)$/.exec(name ?? `categorical:${position}`);
  return `var(${slot ? `--categorical-${(Number(slot[1]) % 7) + 1}` : TOKENS[name]})`;
}

/** Read the calendar day of an ISO date; a stored time without an offset would count as local time. */
function parseDay(value) {
  return Date.parse(value.slice(0, 10));
}

/** Map `[low, high]` onto `[from, to]`; a single value lands in the middle. */
function linearScale(low, high, from, to) {
  return (value) => (high === low ? (from + to) / 2 : from + ((value - low) / (high - low)) * (to - from));
}

/**
 * Round tick values (1, 2 or 5 times a power of ten) that enclose a range.
 *
 * @param {number} low Smallest value.
 * @param {number} high Largest value; equal to `low` up to rounding noise gets 1 % of room on both sides.
 * @param {number} count Wanted number of steps.
 * @returns {number[]} Ascending ticks; the first is at most `low`, the last at least `high`.
 */
export function niceTicks(low, high, count) {
  // A step of the size of the noise would be lost when added to the value, and the loop would not end.
  const pad = high - low <= Math.abs(low) * 1e-9 ? Math.abs(low) / 100 || 1 : 0;
  const raw = (high - low + 2 * pad) / count;
  const base = 10 ** Math.floor(Math.log10(raw));
  const step = base * [1, 2, 5, 10].find((factor) => base * factor >= raw);
  const ticks = [];
  for (let i = Math.floor((low - pad) / step); i <= Math.ceil((high + pad) / step); i += 1) ticks.push(i * step);
  return ticks;
}

/** Write a number the German way with fixed decimals. */
function formatNumber(value, decimals) {
  return value.toLocaleString("de-DE", { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
}

/** Write one UTC date as `TT.MM.`, `Mär 26`, `2026` or, without a style, `TT.MM.JJJJ`. */
function formatDate(time, style) {
  const date = new Date(time);
  const two = (number) => String(number).padStart(2, "0");
  const day = `${two(date.getUTCDate())}.${two(date.getUTCMonth() + 1)}.`;
  const year = date.getUTCFullYear();
  if (style === "day") return day;
  if (style === "month") return `${MONTHS[date.getUTCMonth()]} ${two(year % 100)}`;
  return style === "year" ? String(year) : `${day}${year}`;
}

/**
 * Evenly spaced date ticks; days up to a quarter, months up to three years, years beyond.
 *
 * @param {number} first Start in ms since the epoch.
 * @param {number} last End in ms since the epoch.
 * @param {number} count Most ticks to return, at least two.
 * @returns {{time: number, label: string}[]} Ticks with German labels, without repeated neighbours.
 */
export function dateTicks(first, last, count) {
  const days = (last - first) / DAY;
  const style = days <= 92 ? "day" : days <= 1100 ? "month" : "year";
  const steps = first === last ? 1 : count;
  return Array.from({ length: steps }, (_, i) => {
    const time = first + ((last - first) * i) / (steps - 1 || 1);
    return { time, label: formatDate(time, style) };
  }).filter((tick, i, ticks) => i === 0 || tick.label !== ticks[i - 1].label);
}

/** Split point indices into runs without a gap. */
function runs(length, present) {
  const found = [[]];
  for (let i = 0; i < length; i += 1) {
    if (present(i)) found.at(-1).push(i);
    else if (found.at(-1).length) found.push([]);
  }
  return found.filter((run) => run.length);
}

/** Triangle up or down for a gain or loss, so a marker never relies on colour alone; else a diamond. */
function markerPath(name, x, y, size) {
  const half = size / 2;
  if (name === "up") return `M ${x} ${y - half} L ${x + half} ${y + half} L ${x - half} ${y + half} Z`;
  if (name === "down") return `M ${x} ${y + half} L ${x + half} ${y - half} L ${x - half} ${y - half} Z`;
  return `M ${x} ${y - half} L ${x + half} ${y} L ${x} ${y + half} L ${x - half} ${y} Z`;
}

/** Derive x coordinates and labels in the stored order for categories, or by value otherwise. */
function horizontalAxis(series, markers, type) {
  if (type === "number") return { position: Number, label: (value) => value.toLocaleString("de-DE") };
  if (type === "date") return { position: parseDay, label: formatDate };
  const categories = [...new Set([...series.flatMap((one) => one.x), ...markers.map((one) => one.x)])];
  const positions = new Map(categories.map((value, i) => [value, i]));
  return { position: (value) => positions.get(value), label: (i) => String(categories[i]) };
}

/** Place a limited number of labels across the axis without changing the coordinates of the data. */
function horizontalTicks(times, type, count, label) {
  const [first, last] = [times[0], times.at(-1)];
  if (type === "date") return dateTicks(first, last, count);
  if (type === "number" && first !== last) {
    return niceTicks(first, last, count).filter((value) => value >= first && value <= last)
      .map((time) => ({ time, label: label(time) }));
  }
  const steps = Math.min(times.length, count);
  return Array.from({ length: steps }, (_, i) => {
    const time = times[Math.round(i * (times.length - 1) / (steps - 1 || 1))];
    return { time, label: label(time) };
  });
}

/** Index of the position nearest to a pointer coordinate. */
function nearest(positions, target) {
  return positions.reduce(
    (best, position, i) => (Math.abs(position - target) < Math.abs(positions[best] - target) ? i : best), 0,
  );
}

/** Compute both ends of each bar; stacks accumulate positive and negative values separately. */
function barSpans(lines, stacked) {
  const totals = new Map();
  for (const one of lines) {
    if (one.kind !== "bar" && one.kind !== "stack") continue;
    one.bars = one.y.map((value, i) => {
      if (value === null) return null;
      const key = `${one.pane}:${one.axis}:${one.times[i]}:${value < 0}`;
      const base = stacked ? totals.get(key) ?? 0 : 0;
      const end = base + value;
      totals.set(key, end);
      return { base, end };
    });
  }
}

/**
 * Draw a stored chart panel with its readout line.
 *
 * @param {object} chart A stored panel plus its accessible `label`; older callers may pass just
 *   `series` with dates and optional `overlays` and `pane_heights`. A series' `text` supplies
 *   the server's text per point for the readout. An `hbar` panel also needs `hbar`, `columns` and
 *   `rows`, and may carry the server's readout text per price level in `profile`. A `waterfall`
 *   panel has `steps` instead of series.
 * @param {number} width Width in px.
 * @param {number} height Height of the drawing in px.
 * @returns {Element[]} Readout line and `<svg>`, or one note without any point.
 * @throws {Error} For a band whose series are missing or not on one axis, an unknown overlay, a candle
 *   panel without its four price series or an unreadable volume profile.
 */
export function render({
  series, overlays = [], pane_heights: paneHeights, label, kind = "line", x_type: xType = "date",
  y_range: yRange, unit = "", y_title: yTitle, y2_title: secondUnit, hover_unit: hoverUnit, precision = 2,
  x_title: xTitle, xValues = [], hover, hbar, columns, rows, profile = [], steps,
}, width, height) {
  const markerData = overlays.filter((one) => one.kind === "marker");
  const falls = kind === "waterfall";
  const plotted = falls ? waterfallSeries(steps) : series;
  const axisType = falls ? "category" : xType; // the steps of a waterfall are named, not dated
  const xAxis = horizontalAxis(plotted, markerData, axisType);
  const xLabels = new Map(xValues.map(({ display, value }) => [xAxis.position(value), display]));
  const lines = plotted.map((one, position) => ({
    ...one,
    pane: one.pane ?? 0,
    axis: one.axis ?? "y",
    kind: one.kind ?? kind,
    stroke: color(one.color, position),
    times: one.x.map(xAxis.position),
    y: one.y.map((value) => value === null ? null : Number(value)),
    values: hover?.[position],
  }));
  barSpans(lines, kind === "stack");
  const ohlc = kind === "candle" ? ohlcSeries(lines) : null;
  const levels = kind === "hbar" ? profileLevels(hbar, columns, rows) : [];
  const markers = markerData.map((one) => ({ ...one, time: xAxis.position(one.x) }));
  const times = [...new Set([...lines.flatMap((one) => one.times), ...markers.map((one) => one.time)])]
    .sort((a, b) => a - b);
  if (!times.length) return [el("p", { class: "note" }, "Keine Daten für dieses Diagramm.")];
  const [first, last] = [times[0], times.at(-1)];
  const pointsByTime = new Map(times.map((time) => [time, []]));
  for (const one of lines) {
    one.times.forEach((time, i) => {
      if (one.y[i] !== null) pointsByTime.get(time).push([one, i]);
    });
  }

  const paneCount = 1 + Math.max(0, ...lines.map((one) => one.pane));
  const weights = paneCount === 1 ? [1] : paneHeights ?? PANE_HEIGHTS;
  const total = weights.reduce((sum, weight) => sum + weight, 0);
  const head = falls ? TOP + 12 : TOP; // room for the text above the highest bar
  const usable = height - head - BOTTOM - GAP * (paneCount - 1);
  let offset = head;
  const boxes = weights.map((weight) => {
    const box = { top: offset, bottom: offset + (usable * weight) / total };
    offset = box.bottom + GAP;
    return box;
  });

  const axes = boxes.map((box, pane) => Object.fromEntries(["y", "y2"].map((axis) => {
    const values = lines.filter((one) => one.pane === pane && one.axis === axis)
      .flatMap((one) => one.bars ? one.bars.flatMap((bar) => bar ? [bar.base, bar.end] : []) : one.y);
    if (pane === 0 && axis === "y") {
      // Zones may lie far outside the visible window and must not stretch the axis of a line chart (#251).
      const widening = kind === "line" ? overlays.filter((one) => one.kind !== "zone") : overlays;
      values.push(...widening.flatMap((one) => [one.value, one.low, one.high, one.y]));
      values.push(...levels.flatMap((level) => [level.low, level.high]));
    }
    const numbers = values.filter((value) => typeof value === "number");
    if (!numbers.length) return [axis, null];
    const count = Math.max(2, Math.floor((box.bottom - box.top) / 40));
    const range = pane === 0 && axis === "y" ? yRange : null;
    const bounds = range ?? [Math.min(...numbers), Math.max(...numbers)];
    const ticks = niceTicks(...bounds, count);
    // The tolerance keeps a step of 0.1 at one decimal despite binary rounding.
    const decimals = Math.max(0, -Math.floor(Math.log10(ticks[1] - ticks[0]) + 1e-9));
    const [low, high] = range ?? [ticks[0], ticks.at(-1)];
    return [axis, {
      low,
      high,
      ticks: ticks.filter((value) => !range || (value >= range[0] && value <= range[1]))
        .map((value) => ({ value, label: formatNumber(value, decimals) })),
      at: linearScale(low, high, box.bottom, box.top),
    }];
  })));

  // Room for the widest number beside the plot; 2 px keep the stroke inside an edge without numbers.
  const margin = (axis) => {
    const lengths = axes.flatMap((pane) => pane[axis]?.ticks.map((tick) => tick.label.length) ?? []);
    return lengths.length ? Math.max(...lengths) * CHAR + 6 : 2;
  };
  const [left, right] = [margin("y"), width - margin("y2")];
  // End of the time axis; a volume profile takes the rest of the plot.
  const end = levels.length ? left + (right - left) * PRICE_SHARE : right;
  const barSeries = lines.filter((one) => one.bars);
  // Candle bodies are as wide as the bars of their volume pane.
  const barTimes = [...new Set([...barSeries, ...(ohlc ?? [])].flatMap((one) => one.times))].sort((a, b) => a - b);
  const spacing = Math.min(last - first, ...barTimes.slice(1).map((time, i) => time - barTimes[i]));
  const groupWidth = barTimes.length ? Math.min(48, (end - left) * 0.8 * (spacing / (last - first) || 1)) : 0;
  // One equal slot per step leaves room for its name below the bar.
  const inset = falls ? (end - left) / times.length : groupWidth;
  const x = linearScale(first, last, left + inset / 2, end - inset / 2);
  const bottom = boxes.at(-1).bottom;

  const across = (name, y, more) => svg("line", { class: name, x1: left, x2: right, y1: y, y2: y, ...more });
  const grid = axes.map((pane) => [
    (pane.y ?? pane.y2)?.ticks.map((tick) => across("grid", (pane.y ?? pane.y2).at(tick.value))),
    pane.y?.ticks.map((tick) => svg(
      "text",
      { x: left - 4, y: pane.y.at(tick.value), "text-anchor": "end", "dominant-baseline": "middle" },
      tick.label,
    )),
    pane.y2?.ticks.map((tick) => svg(
      "text",
      { x: right + 4, y: pane.y2.at(tick.value), "dominant-baseline": "middle" },
      tick.label,
    )),
  ]);
  // Category names such as analyst firms or owners can be long: one that would print over its
  // neighbour is left out, the readout still says it. The steps of a waterfall have their own slots.
  let free = -Infinity; // right end of the previous category name
  const xTicks = horizontalTicks(times, axisType, Math.max(2, Math.floor((end - left) / 80)), xAxis.label)
    .map(({ time, label: text }) => {
      const edge = !falls && first !== last;
      const anchor = edge && time === first ? "start" : edge && time === last ? "end" : "middle";
      if (axisType === "category" && !falls) {
        const length = text.length * CAPITAL;
        const from = x(time) - length * { start: 0, middle: 0.5, end: 1 }[anchor];
        if (from < free) return null;
        free = from + length;
      }
      return svg("text", { x: x(time), y: bottom + 13, "text-anchor": anchor }, text);
    });

  const labels = []; // of rules and zones, the important ones first
  const overlayLabel = (text, y, position, important) => {
    if (!text) return;
    labels[important ? "unshift" : "push"]({ text, y: y - 3, onRight: Boolean(position?.endsWith("right")) });
  };
  const behind = []; // zones and bands
  const rules = [];
  for (const overlay of overlays) {
    const y = axes[0].y?.at;
    if (overlay.kind === "hline") {
      rules.push(
        across("hline", y(overlay.value), {
          style: `stroke: ${color(overlay.color ?? "secondary")}`,
          "stroke-width": overlay.width ?? 1,
          "stroke-dasharray": DASHES[overlay.dash ?? "dot"],
        }),
      );
      overlayLabel(overlay.label, y(overlay.value), overlay.label_position, true);
    } else if (overlay.kind === "zone") {
      const [low, high] = [Math.max(overlay.low, axes[0].y.low), Math.min(overlay.high, axes[0].y.high)];
      if (low > high) continue; // outside the visible range
      behind.push(
        svg("rect", {
          class: "zone",
          x: left,
          y: y(high),
          width: end - left,
          height: y(low) - y(high),
          style: `fill: ${color(overlay.color ?? "neutral")}; fill-opacity: ${overlay.opacity ?? 0.1}`,
          stroke: overlay.line_width ? color(overlay.color ?? "neutral") : null,
          "stroke-width": overlay.line_width,
        }),
      );
      overlayLabel(overlay.label, y(low), overlay.label_position, Boolean(overlay.line_width));
    } else if (overlay.kind === "band") {
      const [lower, upper] = [overlay.lower, overlay.upper].map((name) => lines.find((one) => one.name === name));
      if (!lower || !upper || lower.pane !== upper.pane || lower.axis !== upper.axis) {
        throw new Error(`Band needs two series on one axis: ${overlay.lower}, ${overlay.upper}`);
      }
      if (overlay.fill === false) continue;
      const at = axes[upper.pane][upper.axis]?.at;
      const below = new Map(lower.times.map((time, i) => [time, lower.y[i]]));
      // A gap in either series ends one area and starts the next.
      for (const run of runs(upper.x.length, (i) => upper.y[i] !== null && (below.get(upper.times[i]) ?? null) !== null)) {
        const points = [
          ...run.map((i) => `${x(upper.times[i])},${at(upper.y[i])}`),
          ...[...run].reverse().map((i) => `${x(upper.times[i])},${at(below.get(upper.times[i]))}`),
        ];
        behind.push(svg("polygon", {
          class: "band", points: points.join(" "), style: `fill: ${upper.stroke}; fill-opacity: 0.15`,
        }));
      }
    } else if (overlay.kind !== "marker") {
      throw new Error(`Unknown overlay kind: ${overlay.kind}`);
    }
  }
  // A label that would print over a more important one on the same side is left out.
  const shown = labels.filter((one, i) => {
    one.free = !labels.slice(0, i).some((other) => other.free && other.onRight === one.onRight
      && Math.abs(other.y - one.y) < LINE);
    return one.free;
  });
  const labelTexts = shown.map(({ text, y, onRight }) => svg("text", {
    // Beside a volume profile the label stays in the price part: on a bar it would be unreadable.
    x: onRight ? end - 4 : left + 4, y, "text-anchor": onRight ? "end" : "start",
  }, text));

  const drawn = lines.map((one) => {
    if (ohlc?.includes(one)) return null; // drawn as candles
    const at = axes[one.pane][one.axis]?.at;
    const point = (i) => [x(one.times[i]), at(one.y[i])];
    const dot = (i) => {
      const [cx, cy] = point(i);
      return svg("circle", { class: "point", cx, cy, r: 3, style: `fill: ${one.stroke}` });
    };
    if (one.kind === "scatter") return one.y.map((value, i) => value === null ? null : dot(i));
    if (one.bars) {
      const group = barSeries.filter((bar) => bar.pane === one.pane);
      const size = groupWidth / (kind === "stack" ? 1 : group.length);
      const shift = kind === "stack" ? 0 : group.indexOf(one) * size;
      return one.bars.map((bar, i) => {
        if (!bar) return null;
        const [base, end] = [at(bar.base), at(bar.end)];
        const signed = one.color_by_sign && (one.y[i] < 0 ? "down" : "up");
        const paint = bar.color ?? signed;
        const start = x(one.times[i]) - groupWidth / 2 + shift;
        return [
          svg("rect", {
            class: "bar", x: start, y: Math.min(base, end),
            width: size, height: Math.abs(end - base), style: `fill: ${paint ? color(paint) : one.stroke}`,
          }),
          // A waterfall step carries its stored text above the bar.
          bar.text && svg("text", { x: start + size / 2, y: Math.min(base, end) - 4, "text-anchor": "middle" }, bar.text),
        ];
      });
    }
    return runs(one.x.length, (i) => one.y[i] !== null).map((run) => {
      // A polyline with one point draws nothing.
      if (run.length === 1) return dot(run[0]);
      return svg("polyline", {
        class: "series",
        points: run.map((i) => point(i).join(",")).join(" "),
        style: `stroke: ${one.stroke}`,
        "stroke-width": one.width ?? 2,
        "stroke-dasharray": DASHES[one.dash ?? "solid"],
      });
    });
  });
  const marks = markers.map((one) => svg(
    "path",
    {
      class: "marker",
      d: markerPath(one.color, x(one.time), axes[0].y.at(one.y), one.size ?? 11),
      style: `fill: ${color(one.color ?? "neutral")}`,
    },
    svg("title", null, one.text ?? one.label ?? ""),
  ));

  const volume = levels.length ? profileBars(levels, {
    at: axes[0].y.at, left: end + GAP, right, bottom, unit, paint: color,
  }) : null;
  const centres = levels.map(({ low, high }) => axes[0].y.at((low + high) / 2));
  let level = -1; // selected price level of a volume profile

  const crosshair = svg("line", { class: "crosshair", y1: TOP, y2: bottom, visibility: "hidden" });
  const readout = el("p", { class: "chart-readout", "aria-live": "polite" });
  let selected = times.length - 1;

  /** Say date and values of one time. */
  function read(index) {
    const time = times[index];
    const xLabel = xLabels.get(time) ?? xAxis.label(time);
    // The x title of a volume profile belongs to its bars, not to the dates.
    const parts = [xTitle && !levels.length ? `${xTitle} ${xLabel}` : xLabel];
    for (const [one, i] of pointsByTime.get(time)) {
      const suffix = one.pane || one.axis === "y2" ? secondUnit : hoverUnit ?? yTitle ?? unit;
      const value = one.values?.[i]?.display ?? one.text?.[i]
        ?? (formatNumber(one.y[i], precision) + (suffix ? ` ${suffix}` : ""));
      parts.push([OHLC_NAMES[one.kind] ?? one.name, value, one.values && one.text?.[i]].filter(Boolean).join(" "));
    }
    parts.push(...markers.filter((one) => one.time === time).map((one) => one.text ?? one.label).filter(Boolean));
    readout.replaceChildren(parts.join(" · "));
  }

  /** Move the crosshair and the readout to one time, kept inside the data. */
  function select(index) {
    selected = Math.min(Math.max(index, 0), times.length - 1);
    crosshair.setAttribute("x1", x(times[selected]));
    crosshair.setAttribute("x2", x(times[selected]));
    crosshair.setAttribute("visibility", "visible");
    volume?.bars.forEach((bar) => bar.removeAttribute("data-selected"));
    read(selected);
  }

  /** Mark one price level of the volume profile and say its range and volume. */
  function selectLevel(index) {
    level = Math.min(Math.max(index, 0), levels.length - 1);
    volume.bars.forEach((bar) => bar.removeAttribute("data-selected"));
    volume.bars[level].setAttribute("data-selected", "");
    crosshair.setAttribute("visibility", "hidden");
    readout.replaceChildren(profile[level] ?? "");
  }

  /** Select the time, or the price level, nearest to the finger or pointer. */
  function onpointer(event) {
    const box = event.currentTarget.getBoundingClientRect();
    const across = event.clientX - box.left;
    if (volume && across > end) selectLevel(nearest(centres, event.clientY - box.top));
    else select(nearest(times.map((time) => x(time)), across));
  }

  /** Step through the times with the left and right arrows, through price levels with up and down. */
  function onkeydown(event) {
    const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    const rise = volume && { ArrowDown: -1, ArrowUp: 1 }[event.key];
    if (!step && !rise) return;
    event.preventDefault();
    if (step) select(selected + step);
    else selectLevel(level + rise);
  }

  read(selected);
  return [
    readout,
    svg(
      "svg",
      {
        width, height, viewBox: `0 0 ${width} ${height}`, role: "group", "aria-label": label, tabindex: "0",
        onpointerdown: onpointer, onpointermove: onpointer, onkeydown,
      },
      grid,
      svg("line", { class: "axis", x1: left, x2: right, y1: bottom, y2: bottom }),
      xTicks,
      behind,
      volume && [volume.bars, volume.ticks],
      rules,
      labelTexts,
      ohlc && candles(ohlc, x, axes[0].y?.at, groupWidth),
      drawn,
      marks,
      crosshair,
    ),
  ];
}
