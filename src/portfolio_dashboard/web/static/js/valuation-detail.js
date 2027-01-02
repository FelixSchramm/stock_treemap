/**
 * Detail sheet of one stock in Innerer Wert: the stored DCF detail of `GET /api/valuation/<identity>` (#237).
 *
 * The browser only picks the scenario and one of the sensitivity grids; unsaved assumptions are edited and
 * previewed by `valuation-editor.js`.
 */
import { api } from "./api.js";
import { renderCell } from "./cell.js";
import { el } from "./dom.js";
import { lines, named } from "./positions.js";
import { openSheet } from "./sheet.js";
import { termHeading } from "./term.js";
import { draftEditor } from "./valuation-editor.js";
import { dataStatus, filterSelect, kpiTile, note } from "./view.js";

// Lives as long as the page, so the next stock opens with the same scenario and step widths.
const choice = { scenario: null, wacc: null, growth: null };

/**
 * Build a read-only table: a label per row, then its value cells. A column heading named in `terms` is a
 * button that explains it.
 */
export function detailTable({ title, caption, header, rows, terms = {} }) {
  return [
    caption && note(caption),
    el(
      "div",
      // Focusable, so a keyboard user can scroll to the columns off screen.
      { class: "table-scroll theme-table", role: "region", "aria-label": title, tabindex: "0" },
      el(
        "table",
        null,
        el("thead", null, el("tr", null, header.map((column) => (
          el("th", { scope: "col" }, named({ label: column, term: terms[column] }))
        )))),
        el("tbody", null, rows.map(([label, ...cells]) => el(
          "tr",
          null,
          el("th", { scope: "row" }, label),
          cells.map((cell) => el("td", null, renderCell(cell))),
        ))),
      ),
    ),
  ];
}

/** Build the values of all scenarios and their comparison with the price. */
function comparisonSection({ title, texts, table }) {
  return [el("h3", null, title), texts.map((text) => el("p", null, text)), detailTable(table)];
}

/** Build the historical figures with the capital bridge and their sources. */
export function historySection({ title, tables, sources }) {
  return [el("h3", null, title), tables.map(detailTable), dataStatus(sources)];
}

/** Build the stored assumptions of one scenario. */
function assumptionsSection({ title, lines: texts, tables }) {
  return [
    el("h3", null, title),
    texts.map((text) => el("p", null, text)),
    tables.map((table) => [el("h4", null, table.title), detailTable(table)]),
  ];
}

/** Build the "Rechenweg" of one scenario. */
function calculationSection({ title, title_term: titleTerm, empty_note: emptyNote, caption, kpis, steps, note: footnote }) {
  return [
    termHeading("h3", title, titleTerm),
    emptyNote ? note(emptyNote) : [
      note(caption),
      el("div", { class: "kpis" }, kpis.map(kpiTile)),
      steps.map((step) => [
        el("h4", null, step.title),
        detailTable(step.table),
        step.note && el("p", null, step.note),
        step.warning && el("p", { class: "notice" }, step.warning),
      ]),
      note(footnote),
    ],
  ];
}

/** Build the sensitivity grid with its two step widths. */
function sensitivitySection({ title, title_term: titleTerm, text, wacc, growth, variants, footnote }) {
  const grid = el("div");
  function draw() {
    const variant = variants.find((one) => one.wacc === choice.wacc && one.growth === choice.growth);
    grid.replaceChildren(el(
      "div",
      { class: "position" },
      variant.table
        ? [
          detailTable(variant.table),
          variant.notes.length ? [note("Nicht berechenbare Kombinationen (n. v.):"), lines(variant.notes)] : null,
          note(footnote),
        ]
        : [el("p", { class: "notice" }, "Die Sensitivität ist nicht berechenbar, weil:"), lines(variant.blocked)],
    ));
  }
  // A remembered width this snapshot does not hold falls back to the default.
  if (!wacc.options.includes(choice.wacc)) choice.wacc = wacc.default;
  if (!growth.options.includes(choice.growth)) choice.growth = growth.default;
  const selects = [filterSelect(wacc, choice, "wacc", draw), filterSelect(growth, choice, "growth", draw)];
  draw();
  return [termHeading("h3", title, titleTerm), note(text), el("div", { class: "filters" }, selects), grid];
}

/** Build what follows from the assumptions of a stored or previewed scenario. */
function resultSections({ calculation, sensitivity, limits }) {
  return [
    calculationSection(calculation),
    sensitivity && sensitivitySection(sensitivity),
    el("h3", null, limits.title),
    lines(limits.lines),
  ];
}

/** Build the scenario switch and everything that follows the chosen scenario. */
export function scenarioArea({ label: groupLabel, default: fallback }, scenarios, editing) {
  const body = el("div");
  const buttons = scenarios.map(({ label }) => {
    const onclick = () => {
      choice.scenario = label;
      draw();
    };
    return el("button", { type: "button", value: label, onclick }, label);
  });
  function draw() {
    const scenario = scenarios.find((one) => one.label === choice.scenario);
    for (const button of buttons) {
      button.setAttribute("aria-pressed", button.getAttribute("value") === scenario.label);
    }
    const { notices, assumptions } = scenario;
    const results = el("div", { class: "position" });
    /** Show the preview of unsaved input, without one the stored results. */
    function showResults(preview) {
      results.replaceChildren(...[
        preview?.notices.map((text) => el("p", { class: "notice" }, text)),
        resultSections(preview ?? scenario),
        preview?.stored_note && note(preview.stored_note),
      ].flat(Infinity).filter(Boolean));
    }
    showResults(null);
    body.replaceChildren(el(
      "div",
      { class: "position" },
      notices.map((text) => el("p", { class: "notice" }, text)),
      assumptions && assumptionsSection(assumptions),
      editing?.(scenario.label, showResults),
      results,
    ));
  }
  if (!scenarios.some((one) => one.label === choice.scenario)) choice.scenario = fallback;
  draw();
  return [el("div", { class: "segments", role: "group", "aria-label": groupLabel }, buttons), body];
}

/** Build the loaded detail; the values of the overview row stay available at its end. */
function detailContent(data, overview, editing) {
  const { notice, history, manual, scenarios } = data;
  return el(
    "div",
    { class: "position" },
    data.demo_note && el("p", { class: "notice" }, data.demo_note),
    note(data.intro),
    comparisonSection(data.price_comparison),
    notice && [el("p", { class: "notice" }, notice.text), lines(notice.lines)],
    dataStatus(data.data_notes),
    history && historySection(history),
    manual && dataStatus(manual),
    scenarios.length ? scenarioArea(data.scenario_choice, scenarios, editing) : null,
    el("details", null, el("summary", null, "Alle Werte der Übersicht"), overview),
  );
}

/**
 * Open the detail sheet of one overview row: its values as text at once, then the stored detail.
 *
 * @param {{name: string, ticker: ?string, detail_key: ?string, detail_lines: object[]}} row Row of
 *   `GET /api/valuation`; without a `detail_key` there is no stored detail.
 * @param {function(): void} refresh Loads the overview again.
 */
export async function openDetail({ name, ticker, detail_key: key, detail_lines: details }, refresh) {
  const summary = (texts) => el("div", { class: "position" }, lines(texts));
  let overview = summary(details);
  const body = el("div", { class: "position" }, overview);
  openSheet(ticker ? `${name} (${ticker})` : name, body);
  if (!key) return;
  body.append(note("Bewertungsdetails werden geladen …"));

  /** Load the stored detail and draw it; without one the values of the overview stay. */
  async function load() {
    let data;
    try {
      data = await api(`/api/valuation/${encodeURIComponent(key)}`);
    } catch (error) {
      data = { available: false, message: error.message };
    }
    if (data.available) overview = summary(data.detail_lines);
    const { editor } = data;
    const hosted = document.documentElement?.dataset?.hosted === "true";
    const editing = editor && ((label, showResults) => draftEditor(
      key, editor, label, showResults, reload, { savable: !hosted },
    ));
    // A later row has its own body, so a slow answer cannot replace it.
    body.replaceChildren(
      ...(data.available ? [detailContent(data, overview, editing)] : [overview, note(data.message)]),
    );
  }

  /** Load the list and this stock again, after a save or a conflict. */
  function reload() {
    refresh();
    load();
  }

  await load();
}
