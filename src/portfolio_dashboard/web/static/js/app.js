/**
 * Entry point of the web app: wires the shell to the page.
 */
import { readSession } from "./auth/session.js";
import { showRefreshNote, watchRefresh } from "./refresh.js";
import { mountRemovalBanner } from "./report-removal.js";
import { mountReportBar } from "./report-session.js";
import { parseRoute } from "./router.js";
import { closeSheet } from "./sheet.js";
import { protectHostedShell, showRoute, toggleTheme } from "./shell.js";
import { showStatus, watchStatus } from "./status.js";
import { loadTerms } from "./term.js";
import { watchVersion } from "./version.js";

/** Start navigation, data loaders and polling only after the hosted owner check. */
function startDashboard() {
  const tabbar = document.getElementById("tabbar");
  const view = document.getElementById("view");
  const sheet = document.getElementById("sheet");
  const refreshNote = document.getElementById("refresh-note");
  const status = document.getElementById("status");
  const statusAreas = document.getElementById("status-areas");
  const reportBar = document.getElementById("report-bar");
  const removalBanner = document.getElementById("report-removal-banner");

  /** Let the browser's own bars follow the chosen theme. */
  function syncThemeColor() {
    const page = getComputedStyle(document.documentElement).getPropertyValue("--neutral-page").trim();
    document.querySelector('meta[name="theme-color"]').content = page;
  }

  /** Show the view of the current address. */
  function render() {
    closeSheet();
    showRoute(location.hash, tabbar, view);
    showRefreshNote(refreshNote);
    scrollTo(0, 0);
  }

  // An iOS home-screen app reloads the whole page on a tap on <a href="#/…">, so route by pushState.
  document.addEventListener("click", (event) => {
    const link = event.target.closest('a[href^="#/"]');
    if (!link || event.metaKey || event.ctrlKey || event.shiftKey) return;
    event.preventDefault();
    if (location.hash !== link.getAttribute("href")) history.pushState(null, "", link.getAttribute("href"));
    render();
  });
  addEventListener("popstate", render);

  // The dialog itself is only hit outside its content, which is a click on the backdrop.
  sheet.addEventListener("click", (event) => {
    if (event.target === sheet) closeSheet();
  });
  document.getElementById("theme-toggle").addEventListener("click", () => {
    toggleTheme();
    syncThemeColor();
  });

  render();
  // Ahead of the first tap on a label; a failure is shown by that tap, which tries again.
  loadTerms().catch(() => {});
  syncThemeColor();
  if (reportBar) mountReportBar(reportBar);
  if (removalBanner) mountRemovalBanner(removalBanner);
  watchStatus(status, 60_000, statusAreas);
  // Unlike render(), this keeps an open sheet: the user may be reading it when the run ends.
  watchRefresh(document.getElementById("refresh"), document.getElementById("refresh-status"), refreshNote, () => {
    showStatus(status, statusAreas);
    // Handbook, import and report detail show no snapshot data; redrawing would discard form state or scroll.
    const tabId = parseRoute(location.hash).tab.id;
    if (tabId !== "handbuch" && tabId !== "import" && tabId !== "berichte") showRoute(location.hash, tabbar, view);
  });
  watchVersion(() => location.reload());
}

if (document.documentElement?.dataset?.hosted === "true") {
  const returnToLanding = protectHostedShell();
  const session = await readSession().catch(() => null);
  if (session?.authenticated === true && session.owner === true) {
    document.body.hidden = false;
    startDashboard();
  } else {
    returnToLanding();
  }
} else {
  startDashboard();
}
