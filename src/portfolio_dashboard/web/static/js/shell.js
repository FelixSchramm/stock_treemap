/**
 * The frame around the views: tab bar, view heading and theme toggle.
 */
import { analysisView } from "./analysis.js";
import { analysisHash, readAnalysisChoice } from "./analysis-state.js";
import { closeApi, onDenied } from "./api.js";
import { readSession, signOut } from "./auth/session.js";
import { performanceView } from "./depot-performance.js";
import { riskView } from "./depot-risk.js";
import { depotNav, depotView } from "./depot.js";
import { el } from "./dom.js";
import { handbookView } from "./handbook.js";
import { indexView, marketsView } from "./markets.js";
import { reportsArchiveView } from "./report-archive.js";
import { reportDetailView } from "./report-detail.js";
import { importView } from "./report-import.js";
import { endReportSession } from "./report-session.js";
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

/**
 * Start only for the confirmed owner, and show private content only while that still holds.
 *
 * Every change of identity ends this document: it forgets what it holds and the browser loads a new page,
 * so no late answer, selection or job link reaches the next account.
 *
 * @param {function(): void} start Builds the dashboard; called once, after the server has confirmed.
 */
export async function protectHostedShell(start) {
  const returnToLanding = () => location.replace(`/${resumeView(location.hash)}`);
  let left = false;
  let gone = false;
  // Only the newest question counts: an older answer may predate a sign-out in another tab.
  let latest = 0;
  // Where the reader was when the page was covered; the browser takes the focus from an invisible element.
  let focused = null;

  /** Ask the server who this browser is; anything but a confirmed owner is a no. */
  async function confirmOwner() {
    const session = await readSession().catch(() => null);
    return session?.authenticated === true && session.owner === true;
  }

  /** Make the page invisible; not `hidden`, because without layout the reader would lose the place. */
  function cover() {
    focused ??= document.activeElement;
    document.body.setAttribute("data-covered", "");
  }

  /** Close the API, drop every private state and empty the page. */
  function forgetAccount() {
    gone = true;
    closeApi();
    endReportSession();
    document.body.replaceChildren();
  }

  /** Cover the page while its session is in doubt: after a tab change or a refused request. */
  async function verify() {
    if (gone) return;
    cover();
    const turn = ++latest;
    const owner = await confirmOwner();
    if (gone || turn !== latest) return;
    if (!owner) {
      forgetAccount();
      returnToLanding();
    } else if (document.visibilityState !== "hidden") {
      document.body.removeAttribute("data-covered");
      focused?.focus({ preventScroll: true });
      focused = null;
    }
  }

  /** Replace the dashboard at once; only the server can say that the session has ended there. */
  async function signOutHere() {
    forgetAccount();
    const heading = el("h1", { tabindex: "-1" });
    const warning = el("p", { role: "alert" });
    const retry = el("button", { type: "button", onclick: () => attempt() }, "Erneut abmelden");
    document.body.replaceChildren(el("main", { class: "signed-out" }, heading, warning, retry));

    /** Send one logout and say plainly when it was not confirmed. */
    async function attempt() {
      retry.hidden = true;
      heading.textContent = "Abmeldung läuft …";
      warning.textContent = "";
      heading.focus();
      try {
        await signOut();
        location.replace("/");
      } catch {
        heading.textContent = "Abmeldung nicht bestätigt";
        warning.textContent = "Der Server hat die Abmeldung nicht bestätigt. Deine Sitzung kann dort noch bis zu "
          + "acht Stunden gültig sein. Versuche es erneut.";
        retry.hidden = false;
      }
    }
    await attempt();
  }

  addEventListener("pagehide", () => {
    left = true;
    document.body.hidden = true;
  });
  addEventListener("pageshow", (event) => {
    if (event.persisted) returnToLanding();
  });
  document.addEventListener("visibilitychange", () => {
    // The page of an ended session has nothing private left and must stay readable.
    if (gone) return;
    if (document.visibilityState !== "hidden") return verify();
    // Covered before the tab is shown again, and any answer still on its way is outdated.
    latest += 1;
    cover();
  });

  const owner = await confirmOwner();
  if (left || gone) return;
  if (!owner) return returnToLanding();
  onDenied(verify);
  document.body.hidden = false;
  start();
  const signOutButton = document.getElementById("sign-out");
  signOutButton.hidden = false;
  signOutButton.addEventListener("click", signOutHere);
  // Built here, so the direct private app and owner-only hosts ship no link to /accounts.
  if (document.documentElement?.dataset?.ownerOnly !== "true") {
    signOutButton.before(el("a", { id: "accounts-link", href: "/accounts" }, "Konten"));
  }
  const heading = document.querySelector("#view h1");
  if (heading) {
    heading.tabIndex = -1;
    heading.focus({ preventScroll: true });
  }
  if (document.visibilityState === "hidden") cover();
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
  const isHosted = document.documentElement?.dataset?.hosted === "true";
  const parsed = parseRoute(hash);
  // Hosted mode offers no report archive or import: such links open Start.
  const redirected = isHosted && (parsed.tab.id === "import" || parsed.tab.id === "berichte");
  const { tab, sub, query } = redirected ? { tab: TABS[0], sub: null, query: "" } : parsed;
  if (redirected) globalThis.history?.replaceState?.(null, "", `#/${tab.id}`);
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
