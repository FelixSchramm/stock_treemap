/**
 * Shared company picker and sub-area navigation, plus the stored signals and themes. "Innerer Wert"
 * keeps the navigation only and draws its own view. A chosen ad-hoc ticker replaces signals and themes
 * with the view of `adhoc.js`.
 */
import { adhocChoice, adhocForm, adhocOffer, adhocTickers, adhocView, chooseAdhoc } from "./adhoc.js";
import {
  analysisHash, analysisPath, CURRENCIES, MAX_COMPARISONS, RETURN_BASES, WINDOWS,
} from "./analysis-state.js";
import { sparkline } from "../kit/sparkline.js";
import { api } from "./api.js";
import { renderCell } from "./cell.js";
import { el } from "./dom.js";
import { markdown } from "./markdown.js";
import { handbookLinks } from "./positions.js";
import { renderTheme } from "./theme.js";
import { valuationView } from "./valuation.js";
import { filterSelect, note, searchField } from "./view.js";

// Value prefix of the ad-hoc tickers in the company picker, which no key of the catalogue has.
const ADHOC = "adhoc:";

/** Render the fields in snapshot order, including their details and handbook links. */
function signalCard({ fields, reason, note: caption }) {
  return el(
    "section",
    { class: "depot" },
    el("h2", null, "Technische Signale"),
    reason ? el("p", { class: "notice" }, reason) : [
      el("div", { class: "kpis" }, fields.map((field) => el(
        "div",
        { class: "kpi" },
        el("p", { class: "kpi-label" }, field.label),
        renderCell(field),
        field.detail && el("p", { class: "kpi-note" }, field.detail),
        handbookLinks(field.hints),
      ))),
      note(caption),
    ],
  );
}

/** Build the grouped options matching the search, keeping the current choice visible. */
function companyOptions({ groups, companies }, search, selected) {
  const options = groups.map(({ key, label }) => {
    const matches = companies.filter((company) => company.group === key && (
      company.key === selected || `${company.name} ${company.key}`.toLowerCase().includes(search)
    ));
    return matches.length && el("optgroup", { label }, matches.map(({ key, name }) => (
      el("option", { value: key, selected: key === selected }, `${name} · ${key}`)
    )));
  }).filter(Boolean);
  if (selected && !companies.some(({ key }) => key === selected)) {
    options.unshift(el("option", { value: selected, selected: true }, `${selected} (nicht verfügbar)`));
  }
  return options;
}

/** Build the group of the ad-hoc tickers of this page, if there are any. */
function adhocOptions() {
  return adhocTickers().length ? [el("optgroup", { label: "ad hoc" }, adhocTickers().map((ticker) => (
    el("option", { value: ADHOC + ticker, selected: ticker === adhocChoice() }, `${ticker} · ad hoc`)
  )))] : [];
}

/** Build a control with separate API values and visible labels. */
function labelledChoice(label, options, choice, key, update) {
  const onchange = (event) => {
    choice[key] = event.target.value;
    update();
  };
  return el("label", null, label, el("select", { onchange }, Object.entries(options).map(([value, name]) => (
    el("option", { value, selected: choice[key] === value }, name)
  ))));
}

/** Build the company selector and those of the other controls that change something in this sub-area. */
function analysisControls(catalog, effective, choice, change) {
  const search = { search: "" };
  const company = el("select", {
    onchange: (event) => {
      const { value } = event.target;
      if (value.startsWith(ADHOC)) chooseAdhoc(value.slice(ADHOC.length));
      else {
        chooseAdhoc(null);
        choice.company = value;
        choice.compare = choice.compare.map((key) => key === choice.company ? "" : key);
      }
      update();
    },
  });
  const peers = Array.from({ length: MAX_COMPARISONS }, (_, index) => el("select", {
    onchange: (event) => {
      choice.compare[index] = event.target.value;
      update();
    },
  }));
  const feedback = el("p", { class: "note analysis-wide", role: "status" });
  const offer = el("div", { class: "analysis-wide" });
  const compared = effective.includes("compare") ?
    peers.map((select, index) => el("label", null, `Vergleich ${index + 1}`, select)) : [];
  // `update`, because an ad-hoc ticker may have arrived from the form of a tab left meanwhile.
  const others = [
    effective.includes("currency") &&
      filterSelect({ label: "Währung", options: CURRENCIES }, choice, "currency", update),
    effective.includes("total") && labelledChoice("Renditebasis", RETURN_BASES, choice, "total", update),
    effective.includes("months") && labelledChoice("Zeitraum", WINDOWS, choice, "months", update),
  ].filter(Boolean);

  /** Refresh filtered options and exclude the company and the other peers from each peer picker. */
  function filterCompanies() {
    const term = search.search.trim().toLowerCase();
    const matches = catalog.companies.some(({ key, name }) => `${name} ${key}`.toLowerCase().includes(term));
    feedback.replaceChildren(...(matches ? [] : ["Keine Unternehmen gefunden."]));
    const temporary = adhocChoice();
    company.replaceChildren(...companyOptions(catalog, term, temporary ? null : choice.company), ...adhocOptions());
    const { ticker } = catalog.companies.find(({ key }) => key === choice.company) ?? {};
    offer.replaceChildren(...(catalog.adhoc && ticker && !temporary ? [adhocOffer(ticker, update)] : []));
    // Comparison, currency and period change nothing on an ad-hoc ticker.
    for (const control of [...compared, ...others]) control.hidden = Boolean(temporary);
    peers.forEach((select, index) => {
      const selected = choice.compare[index] ?? "";
      const companies = catalog.companies.filter(({ key }) => (
        key !== choice.company && (key === selected || !choice.compare.includes(key))
      ));
      select.replaceChildren(
        el("option", { value: "", selected: !selected }, "Keine Auswahl"),
        ...companyOptions({ groups: catalog.groups, companies }, term, selected),
      );
    });
  }

  /** Apply a changed choice without replacing the controls. */
  function update() {
    filterCompanies();
    change();
  }

  filterCompanies();
  return el(
    "div",
    { class: "filters" },
    searchField(search, "Name oder Kürzel", filterCompanies),
    feedback,
    el("label", { class: "analysis-wide" }, "Unternehmen", company),
    // Only the demo and a server with the operator's opt-in offer ad-hoc tickers.
    catalog.adhoc && [offer, adhocForm(catalog.adhoc.note, update)],
    compared,
    others,
  );
}

/** Build the heading and key figures of the company, as above the themes in Streamlit. */
function companyHeader({ company, key_figures: header }, tabName) {
  return el(
    "section",
    { class: "depot" },
    el("h2", null, company.name),
    note([tabName, company.symbol, company.currency].filter(Boolean).join(" · ")),
    header.reason
      ? note(header.reason)
      : el("div", { class: "kpis key-figures" }, header.figures.map((figure) => el(
        "div",
        { class: "kpi" },
        // The help opens on tap; an "n. v." already opens it as its reason.
        figure.help && !figure.reason
          ? el("details", { class: "kpi-help" },
            el("summary", { class: "kpi-label" }, figure.label), el("p", { class: "kpi-note" }, figure.help))
          : el("p", { class: "kpi-label" }, figure.label),
        renderCell(figure),
        figure.delta && el("p", { class: "kpi-note" }, renderCell(figure.delta)),
        sparkline(figure.chart, `Verlauf ${figure.label}`, figure.chart_type === "bar"),
      ))),
  );
}

/** Build the usage notes, which only concern theme cards, and the glossary. */
function helpSections({ usage, glossary }, withThemes) {
  return [...(withThemes ? [usage] : []), ...glossary].map(({ title, body }) => el(
    "details", { class: "data-status help" }, el("summary", null, title), markdown(body),
  ));
}

/** Build an analysis tab. updateRoute returns false once the view has been replaced. */
export function analysisView(tab, sub, choice, updateRoute) {
  const view = el("div", { class: "analysis depot" }, note("Analyse wird geladen …"));

  /** Load the navigation and catalogue before enabling the analysis controls. */
  async function load() {
    const [navigation, catalog] = await Promise.all([api("/api/analysis/navigation"), api("/api/companies")]);
    const { subs, name: tabName } = navigation.tabs.find(({ key }) => key === tab);
    const area = subs.find(({ key }) => key === sub) ?? subs[0];
    const signals = area.special === "signals";
    const nav = el("nav", { class: "analysis-nav", "aria-label": "Unterbereiche" });
    const content = el("div");
    const help = el("div");
    let latest = 0;

    /** Link every area with the current choices and mark the active one. */
    function linkAreas() {
      nav.replaceChildren(...subs.map(({ key, name }) => el(
        "a", { href: analysisHash(tab, key, choice), "aria-current": key === area.key ? "page" : null }, name,
      )));
    }

    /** Load the analysis data for the current choice and ignore superseded answers. */
    async function showAnalysis() {
      const request = ++latest;
      const temporary = adhocChoice();
      if (temporary) {
        content.replaceChildren(adhocView(temporary));
        return;
      }
      if (!catalog.companies.some(({ key }) => key === choice.company)) {
        content.replaceChildren(note("Dieses Unternehmen ist im Snapshot nicht verfügbar."));
        return;
      }
      content.replaceChildren(note(signals ? "Technische Signale werden geladen …" : "Analyse wird geladen …"));
      let data;
      try {
        data = await api(analysisPath(tab, area.key, choice));
      } catch (error) {
        data = { available: false, message: error.message };
      }
      if (request !== latest) return;
      if (!data.available) content.replaceChildren(note(data.message));
      else {
        content.replaceChildren(
          companyHeader(data, tabName), ...(signals ? [signalCard(data.signals)] : data.themes.map(renderTheme)),
        );
      }
    }

    /** Load the help; without it the analysis stays usable. */
    function showHelp(withThemes) {
      api("/api/analysis-help")
        .then((texts) => help.replaceChildren(...helpSections(texts, withThemes)))
        .catch((error) => help.replaceChildren(note(`Glossar nicht geladen: ${error.message}`)));
    }

    /** Write the new choices to the URL and update links and analysis content. */
    function change() {
      if (!updateRoute(area.key, choice)) return;
      linkAreas();
      showAnalysis();
    }

    // Its overview covers all stocks, so it has no company picker and no analysis controls.
    if (area.special === "valuation") {
      if (!updateRoute(area.key, choice)) return;
      linkAreas();
      view.replaceChildren(nav, valuationView());
      return;
    }

    if (!catalog.available) {
      linkAreas();
      view.replaceChildren(nav, note(catalog.message), help);
      showHelp(false);
      return;
    }
    const company = choice.company || catalog.companies[0].key;
    const compare = (choice.compare ?? catalog.comparisons).filter((key) => key !== company).slice(0, MAX_COMPARISONS);
    choice = { ...choice, company, compare };
    if (!updateRoute(area.key, choice)) return;
    linkAreas();
    view.replaceChildren(analysisControls(catalog, area.controls, choice, change), nav, content, help);
    showAnalysis();
    showHelp(!signals);
  }

  load().catch((error) => view.replaceChildren(note(error.message)));
  return view;
}
