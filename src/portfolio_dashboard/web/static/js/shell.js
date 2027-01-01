/**
 * The frame around the views: tab bar, view heading and theme toggle.
 */
import { analysisView } from "./analysis.js";
import { analysisHash, readAnalysisChoice } from "./analysis-state.js";
import { readSession } from "./auth/session.js";
import { performanceView } from "./depot-performance.js";
import { riskView } from "./depot-risk.js";
import { depotNav, depotView } from "./depot.js";
import { el } from "./dom.js";
import { handbookView } from "./handbook.js";
import { indexView, marketsView } from "./markets.js";
import { reportsArchiveView } from "./report-archive.js";
import { reportDetailView } from "./report-detail.js";
import { importView } from "./report-import.js";
import { parseRoute, resumeView, TABS } from "./router.js";
import { startView } from "./start.js";
import { closeTerm } from "./term.js";
import { watchlistView } from "./watchlist.js";

// View builder per tab id, given the second part of the route; analysis tabs share one view.
const VIEWS = {
  start: startView,
  // An unknown second part opens Bestand.
  depot: (sub) => el("div", { class: "depot depot-area" }, depotNav(sub),
    sub === "rendite" ? performanceView() : sub === "risiko" ? riskView() : depotView()),
  watchlist: watchlistView,
  maerkte: (sub) => (sub === null ? marketsView() : indexView(sub)),
  handbuch: (sub) => handbookView(sub, origin),
};
const analysisAreas = new Map();
let analysisChoice;
// Newest route outside the Handbuch, where «Zurück» leads after a hint.
let origin = null;

/** Start only on current owner authorization, and keep history restores hidden. */
export async function protectHostedShell(start) {
  const returnToLanding = () => location.replace(`/${resumeView(location.hash)}`);
  let left = false;
  addEventListener("pagehide", () => {
    left = true;
    document.body.hidden = true;
  });
  addEventListener("pageshow", (event) => {
    if (event.persisted) returnToLanding();
  });

  const session = await readSession().catch(() => null);
  if (left) return;
  if (session?.authenticated === true && session.owner === true) {
    document.body.hidden = false;
    start();
  } else {
    returnToLanding();
  }
}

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
  // The new page has other labels, after a change of the route as after a refresh of the data.
  closeTerm();
  if (tab.id !== "handbuch" && tab.id !== "import" && tab.id !== "berichte") {
    origin = { href: hash.startsWith("#/") ? hash : `#/${tab.id}`, name: tab.name };
  } else if (tab.id === "handbuch" && sub === null) {
    // Without a section it was opened by the tab bar, not by a hint: there is nothing to go back to.
    origin = null;
  }
  // Built once and only re-marked afterwards, so a keyboard user keeps the focus on the tab.
  if (!tabbar.children.length) {
    tabbar.replaceChildren(...TABS.map((entry) => el("a", { href: `#/${entry.id}` }, entry.name)));
  }
  TABS.forEach((entry, index) => {
    if (entry === tab) tabbar.children[index].setAttribute("aria-current", "page");
    else tabbar.children[index].removeAttribute("aria-current");
  });
  let content;
  if (tab.id === "import") {
    content = importView(origin);
  } else if (tab.id === "berichte") {
    content = sub === null ? reportsArchiveView(query, origin) : reportDetailView(sub, origin, query);
  } else if (tab.subs) {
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
      origin = { href: nextHash, name: tab.name };
      if (nextHash !== currentHash) {
        history.replaceState(null, "", nextHash);
        currentHash = nextHash;
      }
      updateAnalysisLinks(tabbar);
      return true;
    });
  } else {
    content = VIEWS[tab.id](sub);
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
