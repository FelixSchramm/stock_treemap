/**
 * The frame around the views: tab bar, view heading and theme toggle.
 */
import { analysisView } from "./analysis.js";
import { analysisHash, readAnalysisChoice } from "./analysis-state.js";
import { depotView } from "./depot.js";
import { el } from "./dom.js";
import { indexView, marketsView } from "./markets.js";
import { parseRoute, TABS } from "./router.js";
import { startView } from "./start.js";
import { watchlistView } from "./watchlist.js";

// View builder per tab id, given the second part of the route; the other tabs get theirs with later issues.
const VIEWS = {
  start: startView,
  depot: depotView,
  watchlist: watchlistView,
  maerkte: (sub) => (sub === null ? marketsView() : indexView(sub)),
};
const analysisAreas = new Map();
let analysisChoice;

/** Keep the tab links shareable, including the last sub-area of each analysis tab. */
function updateAnalysisLinks(tabbar) {
  TABS.forEach((tab, index) => {
    if (tab.subs) {
      tabbar.children[index].setAttribute("href", analysisHash(tab.id, analysisAreas.get(tab.id), analysisChoice));
    }
  });
}

/**
 * Draw the tab bar and the view of one route.
 *
 * @param {string} hash `location.hash`.
 * @param {Element} tabbar Navigation element.
 * @param {Element} view Main element.
 */
export function showRoute(hash, tabbar, view) {
  const { tab, sub, query } = parseRoute(hash);
  // Built once and only re-marked afterwards, so a keyboard user keeps the focus on the tab.
  if (!tabbar.children.length) {
    tabbar.replaceChildren(...TABS.map((entry) => el("a", { href: `#/${entry.id}` }, entry.name)));
  }
  TABS.forEach((entry, index) => {
    if (entry === tab) tabbar.children[index].setAttribute("aria-current", "page");
    else tabbar.children[index].removeAttribute("aria-current");
  });
  let content;
  if (tab.subs) {
    analysisAreas.set(tab.id, sub);
    const choice = readAnalysisChoice(query);
    analysisChoice = choice;
    let currentHash = hash;
    content = analysisView(tab.id, sub, choice, (area, updatedChoice) => {
      // The catalogue can finish loading after the user has left this view.
      if (!view.contains(content)) return false;
      analysisChoice = updatedChoice;
      analysisAreas.set(tab.id, area);
      const nextHash = analysisHash(tab.id, area, updatedChoice);
      if (nextHash !== currentHash) {
        history.replaceState(null, "", nextHash);
        currentHash = nextHash;
      }
      updateAnalysisLinks(tabbar);
      return true;
    });
  } else {
    content = VIEWS[tab.id]?.(sub) ?? el("p", { class: "placeholder" }, "Diese Ansicht folgt in einem späteren Schritt.");
  }
  updateAnalysisLinks(tabbar);
  view.replaceChildren(el("h1", null, tab.name), content);
}

/**
 * Switch between dark and light and remember the choice.
 */
export function toggleTheme() {
  const root = document.documentElement;
  const theme = root.dataset.theme === "light" ? "dark" : "light";
  root.dataset.theme = theme;
  try {
    localStorage.setItem("theme", theme);
  } catch {
    // Storage blocked: the choice lasts until the next reload.
  }
}
