/** Draw a stored ThemeData card. The panel and series kinds select the chart glyphs. */
import { render as renderHeatmap } from "../kit/heatmap.js";
import { color } from "../kit/line.js";
import { renderCell } from "./cell.js";
import { el } from "./dom.js";
import { handbookLinks } from "./positions.js";
import { lineArea, note } from "./view.js";

const CHART_KINDS = new Set(["line", "bar", "stack", "scatter", "candle", "heatmap", "waterfall", "hbar"]);
// One legend entry stands for the four price series of the candles: up and down day.
const CANDLE_SWATCH = "linear-gradient(90deg, var(--finance-up) 50%, var(--finance-down) 50%)";
const CANDLE_PARTS = new Set(["high", "low", "close"]);

/** Use the server's display text; a linked document opens in a new tab without access to the app. */
function detailValue(cell, type) {
  return type === "link" && cell.value != null
    ? el("a", { href: cell.value, target: "_blank", rel: "noopener" }, cell.display)
    : renderCell(cell);
}

/** Render the panel data as an accessible, horizontally scrollable table. */
function detailTable({ columns, rows, types }, title) {
  return el(
    "div", { class: "table-scroll theme-table", tabindex: "0", role: "region", "aria-label": title },
    el("table", null,
      el("thead", null, el("tr", null, columns.map((column) => el("th", { scope: "col" }, column)))),
      el("tbody", null, rows.map((row) => el("tr", null, row.map((value, i) => (
        el(i === 0 ? "th" : "td", i === 0 ? { scope: "row" } : null, detailValue(value, types[i]))
      ))))),
    ),
  );
}

/** Quote CSV fields and keep provider text from being interpreted as a spreadsheet formula. */
function csvField(value, type) {
  let text = String(value ?? "");
  if (
    typeof value === "string" && type !== "number" && type !== "decimal"
    && (/^[=+@-]/.test(value.trimStart()) || /^[\t\r\n]/.test(value))
  ) {
    text = "'" + text;
  }
  return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
}

/** Download the same raw rows shown by the table. The object URL only lives for this click. */
function downloadCsv({ columns, rows, types }, index) {
  const csv = [
    columns.map((column) => csvField(column)).join(","),
    ...rows.map((row) => row.map((cell, i) => csvField(cell.value, types[i])).join(",")),
  ].join("\r\n");
  const url = URL.createObjectURL(new Blob(["\uFEFF", csv, "\r\n"], { type: "text/csv;charset=utf-8" }));
  const link = el("a", { download: `analyse_${index + 1}.csv` });
  // Only the URL just created here can bypass the builder's checks for data-supplied links.
  link.setAttribute("href", url);
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

/** Identify named series by the same tokens the chart uses. */
function seriesLegend(panel) {
  const entries = panel.series.map((one, index) => one.name && !CANDLE_PARTS.has(one.kind) && el(
    "li", null,
    el("span", {
      style: `background: ${one.kind === "open" ? CANDLE_SWATCH : color(one.color, index)}`, "aria-hidden": "true",
    }),
    one.name,
  )).filter(Boolean);
  return entries.length > 1 && el("ul", { class: "theme-legend", "aria-label": "Datenreihen" }, entries);
}

/** Draw a panel based on its kind; defer expanding large chart tables until they are opened. */
function renderPanel(panel, view, index) {
  const title = el("h3", null, panel.title);
  if (panel.kind !== "table" && !CHART_KINDS.has(panel.kind)) {
    return el("section", { class: "theme-panel" }, title, note("Diese Diagrammart wird noch nicht unterstützt."));
  }
  const download = el("button", { type: "button", onclick: () => downloadCsv(view.details, index) }, "CSV herunterladen");
  if (panel.kind === "table") {
    return el("section", { class: "theme-panel" }, title, detailTable(view.details, panel.title), download);
  }
  const details = el("div");
  const ontoggle = ({ currentTarget }) => {
    if (currentTarget.open && !details.children.length) details.append(detailTable(view.details, panel.title));
  };
  return el(
    "section", { class: "theme-panel" }, title,
    panel.show_legend !== false && seriesLegend(panel),
    lineArea({
      ...panel, label: panel.title, xValues: view.x_values, hover: view.hover, profile: view.profile,
      texts: view.heatmap,
    }, panel.height ?? undefined, panel.kind === "heatmap" ? renderHeatmap : undefined),
    el("details", { ontoggle }, el("summary", null, "Details"), details, download),
  );
}

/** Draw all panels of an available theme, or display its stored German reason. */
export function renderTheme(theme) {
  return el(
    "article", { class: "theme depot" }, el("h2", null, theme.title),
    theme.hints?.length > 0 && handbookLinks(theme.hints),
    theme.status === "unavailable"
      ? el("p", { class: "notice" }, theme.reason)
      : [
        theme.takeaway && el("p", null, theme.takeaway),
        theme.note && note(theme.note),
        theme.panels.map((panel, i) => renderPanel(panel, theme.panel_views?.[i], i)),
        theme.source && note(`Quelle: ${theme.source}`),
      ],
  );
}
