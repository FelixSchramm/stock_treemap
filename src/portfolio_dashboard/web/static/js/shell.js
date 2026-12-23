/**
 * The frame around the views: tab bar, view heading and theme toggle.
 */
import { depotView } from "./depot.js";
import { el } from "./dom.js";
import { marketsView } from "./markets.js";
import { parseRoute, TABS } from "./router.js";
import { watchlistView } from "./watchlist.js";

// View builder per tab id, given the second part of the route; the other tabs get theirs with later issues.
const VIEWS = {
  depot: depotView,
  watchlist: watchlistView,
  // `#/maerkte/<index>` shows the placeholder until the index detail exists (#227).
  maerkte: (sub) => (sub === null ? marketsView() : null),
};

/**
 * Draw the tab bar and the view of one route.
 *
 * @param {string} hash `location.hash`.
 * @param {Element} tabbar Navigation element.
 * @param {Element} view Main element.
 */
export function showRoute(hash, tabbar, view) {
  const { tab, sub } = parseRoute(hash);
  // Built once and only re-marked afterwards, so a keyboard user keeps the focus on the tab.
  if (!tabbar.children.length) {
    tabbar.replaceChildren(...TABS.map((entry) => el("a", { href: `#/${entry.id}` }, entry.name)));
  }
  TABS.forEach((entry, index) => {
    if (entry === tab) tabbar.children[index].setAttribute("aria-current", "page");
    else tabbar.children[index].removeAttribute("aria-current");
  });
  view.replaceChildren(
    el("h1", null, tab.name),
    VIEWS[tab.id]?.(sub) ?? el(
      "div",
      null,
      sub !== null && tab.subs && el("p", { class: "sub-area" }, tab.subs[sub]),
      el("p", { class: "placeholder" }, "Diese Ansicht folgt in einem späteren Schritt."),
    ),
  );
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
