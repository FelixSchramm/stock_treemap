/** Draw a stored ThemeData card. The panel and series kinds select the chart glyphs. */
import { color, formatDate, parseDay } from "../kit/line.js";
import { el } from "./dom.js";
import { lineArea, note } from "./view.js";

const CHART_KINDS = new Set(["line", "bar", "stack", "scatter"]);
const NUMBERS = new Intl.NumberFormat("de-DE", { maximumSignificantDigits: 16 });

/** Reuse stored detail rows or align the displayed series by x and occurrence. */
function panelData(panel) {
  const labelType = panel.label_type ?? panel.x_type;
  const label = panel.x_name ?? (labelType === "date" ? "Datum" : "Index");
  if (panel.columns.length || panel.kind === "table") {
    return {
      columns: [label, ...panel.columns], types: [labelType, ...panel.column_types],
      rows: panel.rows.map((row, i) => [panel.labels[i], ...row]),
    };
  }
  const rows = new Map();
  panel.series.forEach((one, column) => {
    const counts = new Map();
    one.x.forEach((x, i) => {
      const occurrence = counts.get(x) ?? 0;
      counts.set(x, occurrence + 1);
      if (!rows.has(x)) rows.set(x, []);
      const matches = rows.get(x);
      matches[occurrence] ??= [x, ...Array(panel.series.length).fill(null)];
      matches[occurrence][column + 1] = one.y[i];
    });
  });
  return {
    columns: [label, ...panel.series.map((one) => one.name)],
    types: [labelType, ...panel.series.map(() => "number")],
    rows: [...rows.values()].flat(),
  };
}

/** Display encoded table cells and leave the underlying values intact for CSV export. */
function detailValue(value, type) {
  if (value == null) return el("span", { title: "Kein Wert in den gespeicherten Paneldaten." }, "n. v.");
  if (type === "link") return el("a", { href: value }, "Dokument öffnen");
  if (type === "date" || type === "calendar_date") return formatDate(parseDay(value));
  if (type === "boolean") return value ? "Ja" : "Nein";
  if (typeof value === "number") return NUMBERS.format(value);
  return value;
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
function csvField(value) {
  let text = String(value ?? "");
  if (typeof value === "string" && (/^[=+@-]/.test(value.trimStart()) || /^[\t\r\n]/.test(value))) {
    text = "'" + text;
  }
  return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
}

/** Download the same raw rows shown by the table. The object URL only lives for this click. */
function downloadCsv({ columns, rows }, index) {
  const csv = [columns, ...rows].map((row) => row.map(csvField).join(",")).join("\r\n");
  const url = URL.createObjectURL(new Blob(["\uFEFF", csv, "\r\n"], { type: "text/csv;charset=utf-8" }));
  const link = el("a", { download: `analyse_${index + 1}.csv` });
  // Only the URL just created here can bypass the builder's checks for data-supplied links.
  link.setAttribute("href", url);
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

/** Identify named series by the same tokens the chart uses. */
function seriesLegend(panel) {
  const entries = panel.series.map((one, index) => one.name && el(
    "li", null, el("span", { style: `background: ${color(one.color, index)}`, "aria-hidden": "true" }), one.name,
  )).filter(Boolean);
  return entries.length > 1 && el("ul", { class: "theme-legend", "aria-label": "Datenreihen" }, entries);
}

/** Draw a panel based on its kind; defer expanding large chart tables until they are opened. */
function renderPanel(panel, index) {
  const title = el("h3", null, panel.title);
  if (panel.kind !== "table" && !CHART_KINDS.has(panel.kind)) {
    return el("section", { class: "theme-panel" }, title, note("Diese Diagrammart wird noch nicht unterstützt."));
  }
  const download = el("button", { type: "button", onclick: () => downloadCsv(panelData(panel), index) }, "CSV herunterladen");
  if (panel.kind === "table") {
    return el("section", { class: "theme-panel" }, title, detailTable(panelData(panel), panel.title), download);
  }
  const details = el("div");
  const ontoggle = ({ currentTarget }) => {
    if (currentTarget.open && !details.children.length) details.append(detailTable(panelData(panel), panel.title));
  };
  return el(
    "section", { class: "theme-panel" }, title,
    panel.show_legend !== false && seriesLegend(panel),
    lineArea({ ...panel, label: panel.title }, panel.height ?? undefined),
    el("details", { ontoggle }, el("summary", null, "Details"), details, download),
  );
}

/** Draw all panels of an available theme, or display its stored German reason. */
export function renderTheme(theme) {
  return el(
    "article", { class: "theme depot" }, el("h2", null, theme.title),
    theme.status === "unavailable"
      ? el("p", { class: "notice" }, theme.reason)
      : [
        theme.takeaway && el("p", null, theme.takeaway),
        theme.note && note(theme.note),
        theme.panels.map(renderPanel),
        theme.source && note(`Quelle: ${theme.source}`),
      ],
  );
}
