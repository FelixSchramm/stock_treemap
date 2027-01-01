/** The owner's approval page: who asks for access, since when, and the decision.
 * It shows only what an account gave the sign-in provider, never any product data. Account holders choose
 * their names and addresses, so these reach the page as text only. */

import { api, onDenied, post } from "../api.js";
import { el } from "../dom.js";

const ACCOUNTS = "/api/accounts";
const STATES = { waiting: "wartet auf Freigabe", approved: "freigegeben", rejected: "abgelehnt", blocked: "gesperrt" };
const ACTIONS = [
  { path: "approve", state: "approved", label: "Freigeben" },
  { path: "reject", state: "rejected", label: "Ablehnen" },
  { path: "block", state: "blocked", label: "Sperren" },
];
const DATE = { day: "2-digit", month: "2-digit", year: "numeric" };

const list = document.getElementById("accounts-list");
const message = document.getElementById("accounts-message");
// The list as drawn, so a recheck that changes nothing keeps the focus and the place.
let shown = "";
let turn = 0;
let busy = false;

/** Take the names off the page; an answer still on its way is void. */
function clear() {
  turn += 1;
  shown = "";
  list.replaceChildren();
}

/** Keep the names unseen while the page is away; the session may end meanwhile. */
function cover() {
  turn += 1;
  document.body.setAttribute("data-covered", "");
}

/** One account with the actions that would change its state. */
function row(account) {
  const address = account.email || "ohne E-Mail-Adresse";
  const date = new Date(account.created_at).toLocaleDateString("de-DE", DATE);
  return el("li", { id: `account-${account.id}`, tabindex: "-1" },
    el("h2", null, account.name || "Ohne Namen"),
    el("p", null, address),
    el("p", { class: "auth-hint" }, `Registriert am ${date} · ${STATES[account.state]}`),
    el("div", { class: "accounts-actions" }, ACTIONS.filter(({ state }) => state !== account.state).map(
      (action) => el("button", {
        type: "button", class: "auth-button", "aria-label": `${action.label}: ${address}`,
        onclick: () => decide(account, address, action),
      }, action.label))));
}

/** Draw what the server holds now and report whether that worked; only the newest answer counts. */
async function load() {
  const current = ++turn;
  let loaded = false;
  try {
    const { accounts } = await api(ACCOUNTS);
    if (current !== turn) return false;
    const next = JSON.stringify(accounts);
    if (next !== shown) {
      shown = next;
      list.replaceChildren(...accounts.map(row));
    }
    const waiting = accounts.filter(({ state }) => state === "waiting").length;
    message.textContent = accounts.length ? `Wartet auf Freigabe: ${waiting}` : "Noch keine Konten.";
    loaded = true;
  } catch (error) {
    if (current !== turn) return false;
    clear();
    message.textContent = error.message;
  }
  // A decision can end after the tab was left; the names stay covered until the check on return.
  if (document.visibilityState !== "hidden") document.body.removeAttribute("data-covered");
  return loaded;
}

/** Send one decision at a time and show the stored result. */
async function decide(account, address, action) {
  if (busy) return;
  busy = true;
  message.textContent = "Wird gespeichert …";
  let failure = "";
  try {
    await post(`${ACCOUNTS}/${encodeURIComponent(account.id)}/${action.path}`, {});
  } catch (error) {
    failure = error.message;
  }
  if (await load()) message.textContent = failure || `Gespeichert: ${address} ist ${STATES[action.state]}.`;
  document.getElementById(`account-${account.id}`)?.focus();
  busy = false;
}

onDenied(() => {
  clear();
  location.replace("/");
});
document.addEventListener("visibilitychange", () => (document.visibilityState === "hidden" ? cover() : load()));
addEventListener("pagehide", cover);
addEventListener("pageshow", (event) => {
  if (event.persisted) load();
});
await load();
