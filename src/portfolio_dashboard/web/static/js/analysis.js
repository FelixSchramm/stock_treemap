/**
 * Shared company picker and sub-area navigation, plus the stored signals and Technik themes.
 */
import {
  analysisHash, analysisPath, CURRENCIES, MAX_COMPARISONS, RETURN_BASES, WINDOWS,
} from "./analysis-state.js";
import { api } from "./api.js";
import { renderCell } from "./cell.js";
import { el } from "./dom.js";
import { handbookLinks } from "./positions.js";
import { renderTheme } from "./theme.js";
import { filterSelect, note, searchField } from "./view.js";

// Technik sub-areas whose themes the renderer can draw; the other sub-areas follow later.
const TECHNIK_THEMES = new Set(["trend-marken", "momentum", "volatilitaet", "volumen"]);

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

/** Build the primary company and comparison selectors and the three analysis controls. */
function analysisControls(catalog, choice, change) {
  const search = { search: "" };
  const company = el("select", {
    onchange: (event) => {
      choice.company = event.target.value;
      choice.compare = choice.compare.map((key) => key === choice.company ? "" : key);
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

  /** Refresh filtered options and exclude the company and the other peers from each peer picker. */
  function filterCompanies() {
    const term = search.search.trim().toLowerCase();
    const matches = catalog.companies.some(({ key, name }) => `${name} ${key}`.toLowerCase().includes(term));
    feedback.replaceChildren(...(matches ? [] : ["Keine Unternehmen gefunden."]));
    company.replaceChildren(...companyOptions(catalog, term, choice.company));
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

  /** Apply a company or comparison change without replacing the controls. */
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
    peers.map((select, index) => el("label", null, `Vergleich ${index + 1}`, select)),
    filterSelect({ label: "Währung", options: CURRENCIES }, choice, "currency", change),
    labelledChoice("Renditebasis", RETURN_BASES, choice, "total", change),
    labelledChoice("Zeitraum", WINDOWS, choice, "months", change),
  );
}

/** Build an analysis tab. updateRoute returns false once the view has been replaced. */
export function analysisView(tab, sub, choice, updateRoute) {
  const view = el("div", { class: "analysis depot" }, note("Analyse wird geladen …"));

  /** Load the navigation and catalogue before enabling the analysis controls. */
  async function load() {
    const [navigation, catalog] = await Promise.all([api("/api/analysis/navigation"), api("/api/companies")]);
    const { subs } = navigation.tabs.find(({ key }) => key === tab);
    const area = subs.find(({ key }) => key === sub) ?? subs[0];
    const signals = area.special === "signals";
    const themed = tab === "technik" && TECHNIK_THEMES.has(area.key);
    const nav = el("nav", { class: "analysis-nav", "aria-label": "Unterbereiche" });
    const content = el("div");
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
      else if (signals) content.replaceChildren(signalCard(data.signals));
      else content.replaceChildren(...data.themes.map(renderTheme));
    }

    /** Write the new choices to the URL and update links and analysis content. */
    function change() {
      if (!updateRoute(area.key, choice)) return;
      linkAreas();
      if (signals || themed) showAnalysis();
    }

    if (!catalog.available) {
      linkAreas();
      view.replaceChildren(nav, note(catalog.message));
      return;
    }
    const company = choice.company || catalog.companies[0].key;
    choice = { ...choice, company, compare: choice.compare.filter((key) => key !== company) };
    if (!updateRoute(area.key, choice)) return;
    linkAreas();
    view.replaceChildren(analysisControls(catalog, choice, change), nav, content);
    if (signals || themed) showAnalysis();
    else content.replaceChildren(note("Diese Ansicht folgt in einem späteren Schritt."));
  }

  load().catch((error) => view.replaceChildren(note(error.message)));
  return view;
}
