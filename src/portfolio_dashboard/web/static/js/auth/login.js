/** Public account views: sign-in, registration, verification, recovery and the signed-in account.
 * Branding, provider settings, the return address, destinations and what the account view says belong to
 * the host. Messages are chosen here by error code, so provider texts never reach the page. */

import { loadFirebase } from "./firebase.js";
import { exchangeSession, readSession, signOut } from "./session.js";

const CANCELLED = new Set(["auth/popup-closed-by-user", "auth/cancelled-popup-request"]);
const WEAK = new Set(["auth/weak-password", "auth/password-does-not-meet-requirements"]);
// Answering these would tell a registered address apart from an unknown one.
const CONCEALED = new Set(["auth/user-not-found", "auth/user-disabled"]);
const FAILURE = "Anmeldung fehlgeschlagen. Bitte versuche es erneut.";
const UNAVAILABLE = "Anmeldung derzeit nicht verfügbar.";
const THROTTLED = "Zu viele Versuche. Warte ein paar Minuten und versuche es erneut.";
const CORRECT = "Bitte korrigiere die markierten Felder.";
const MAIL_SENT = "E-Mail gesendet. Prüfe auch den Spam-Ordner.";
const EXHAUSTED = "Erneut senden ist jetzt ausgeschöpft.";
const RECOVERY_SENT = "Falls zu dieser Adresse ein Konto besteht, erhältst du eine E-Mail mit einem Link. "
  + "Prüfe auch den Spam-Ordner.";
const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const EMAIL_HINT = "Gib eine vollständige E-Mail-Adresse ein, zum Beispiel name@example.de.";
const MIN_PASSWORD = 6; // Firebase's minimum. A stricter project policy answers with its own error code.
const RESEND_LIMIT = 3;
const HEADINGS = {
  login: "Anmelden", register: "Konto erstellen", pending: "E-Mail bestätigen", recovery: "Passwort zurücksetzen",
};
// What the account view says depends on the owner's decision.
const ACCESS_HEADINGS = { approved: "Mein Bereich", waiting: "Wartet auf Freigabe", rejected: "Nicht freigegeben" };
const STILL_WAITING = "Noch nicht freigegeben.";
const BLOCKED = 423; // The session API's answer for a blocked account.
const LIMITED = 429; // The session API's answer after too many sign-ins.
const SIGNED_OUT = "Du bist abgemeldet.";
const UNCONFIRMED = "Die Abmeldung auf dem Server ist nicht bestätigt. Deine Sitzung kann dort noch bis zu "
  + "acht Stunden gültig sein.";
const UNCHECKED = "Deine Anmeldung konnte nicht geprüft werden. Bitte melde dich erneut an.";

/**
 * Wire the host's labeled views. Only one provider operation and exchange may be pending.
 *
 * `onSession(session)` returns the message to show while the host leaves the page, or an empty one to keep
 * the visitor here in the account view.
 */
export async function mountLogin(panel, onSession, loadProvider = loadFirebase) {
  const { project, apiKey, returnUrl } = panel.dataset;
  const configured = Boolean(project && apiKey);
  const $ = (id) => document.getElementById(`auth-${id}`);
  const views = {
    login: $("actions"), register: $("register-form"), pending: $("pending"), recovery: $("recovery-form"),
    account: $("account"),
  };
  const heading = $("heading");
  const message = $("message");
  const form = $("form");
  const google = $("google");
  const submit = $("submit");
  const email = $("email");
  const password = $("password");
  const newEmail = $("new-email");
  const newPassword = $("new-password");
  const repeat = $("new-repeat");
  const recoveryEmail = $("recovery-email");
  const resend = $("resend");
  const back = $("back");
  const logout = $("logout");
  const check = $("check");
  const retry = $("logout-retry");
  const buttons = [
    google, submit, $("forgot"), $("register"), $("register-submit"), $("register-cancel"),
    resend, back, $("recovery-submit"), $("recovery-cancel"),
  ];
  const hints = new Map([
    [newEmail, $("new-email-error")], [newPassword, $("new-password-error")],
    [repeat, $("new-repeat-error")], [recoveryEmail, $("recovery-email-error")],
  ]);
  let view = "login";
  let busy = true;
  let signedIn = false;
  let checks = 0;
  let resends = 0;
  let provider;

  /** Keep accessible status outside the busy controls so updates are announced immediately. */
  function setBusy(value) {
    busy = value;
    for (const element of Object.values(views)) element.setAttribute("aria-busy", String(value));
    for (const button of buttons) button.disabled = value || signedIn || !configured;
    // Signing out needs the server session only, not the provider.
    logout.disabled = retry.disabled = value;
    if (resends >= RESEND_LIMIT) resend.disabled = true;
  }

  /** Show or remove the correction hint of one validated field. */
  function hint(input, problem) {
    hints.get(input).textContent = problem;
    input.setAttribute("aria-invalid", String(Boolean(problem)));
  }

  /** Apply all hints, move to the first field that needs a correction and report whether none does. */
  function valid(fields) {
    for (const [input, problem] of fields) hint(input, problem);
    const first = fields.find(([, problem]) => problem)?.[0];
    first?.focus();
    return !first;
  }

  /** Leaving a view or the page takes every typed value and hint with it. */
  function clearInputs() {
    for (const input of [email, password, ...hints.keys()]) input.value = "";
    for (const input of hints.keys()) hint(input, "");
    $("pending-email").textContent = "";
  }

  /** Switch to one view with empty fields and announce it through its heading. */
  function show(name, title = HEADINGS[name]) {
    view = name;
    for (const [key, element] of Object.entries(views)) element.hidden = key !== name;
    retry.hidden = true;
    clearInputs();
    heading.textContent = title;
    message.textContent = "";
    heading.focus();
  }

  /** Explain that the address needs verification, keeping the provider session for a resend. */
  function showPending(address) {
    show("pending");
    $("pending-email").textContent = address;
  }

  /** Fill the account view with what this account may see and return its heading. Unknown means waiting. */
  function describe({ owner, account_state: state }) {
    const access = Object.hasOwn(ACCESS_HEADINGS, state) ? state : "waiting";
    for (const name of Object.keys(ACCESS_HEADINGS)) $(`${name}-text`).hidden = name !== access;
    check.hidden = access === "approved";
    $("accounts").hidden = !owner || panel.dataset.ownerOnly === "true";
    return ACCESS_HEADINGS[access];
  }

  /** Hand the confirmed session to the host; it leaves the page or keeps the visitor in the account view. */
  function activate(session) {
    signedIn = true;
    clearInputs();
    const leaving = onSession(session);
    if (!leaving) {
      const title = describe(session);
      if (view !== "account") return show("account", title);
      // A confirmed recheck only uncovers the view. A covered button has lost the focus by then.
      heading.textContent = title;
      message.textContent = "";
      views.account.hidden = false;
      if (document.activeElement === document.body) heading.focus();
      return;
    }
    for (const element of Object.values(views)) element.hidden = true;
    retry.hidden = true;
    heading.textContent = "Angemeldet";
    message.textContent = leaving;
  }

  /** Leave the account view at once and say plainly when the server has not confirmed it. */
  async function leave() {
    if (busy) return;
    signedIn = false;
    show("login");
    setBusy(true);
    message.textContent = "Abmeldung läuft …";
    try {
      await signOut();
      message.textContent = SIGNED_OUT;
    } catch {
      message.textContent = UNCONFIRMED;
      retry.hidden = false;
    } finally {
      setBusy(false);
    }
  }

  /** Keep the account view covered while it may be outdated; a check on its way is void. */
  function cover() {
    checks += 1;
    if (signedIn && view === "account") views.account.hidden = true;
  }

  /** Ask again before the covered account view is shown once more. */
  async function recheck() {
    if (!signedIn || view !== "account") return;
    cover();
    const turn = checks;
    const state = await readSession().catch(() => null);
    // A sign-out, another tab change or a newer check has taken over meanwhile.
    if (turn !== checks || !signedIn || view !== "account") return;
    if (state?.authenticated) {
      activate(state);
    } else {
      signedIn = false;
      show("login");
      setBusy(false);
      message.textContent = state ? SIGNED_OUT : UNCHECKED;
    }
  }

  /** Drop the in-memory provider session. */
  function release(sdk) {
    return sdk.clear().catch(() => {
      // A new document also clears the in-memory SDK if sign-out fails.
      location.reload();
      throw new Error("Provider sign-out failed");
    });
  }

  /** Run one provider operation at a time and answer a failure by its code alone. */
  async function run(progress, operation, failure) {
    if (busy || signedIn || !configured) return;
    setBusy(true);
    message.textContent = progress;
    try {
      try {
        provider ??= await loadProvider({ project, apiKey, returnUrl });
      } catch {
        message.textContent = "Anmeldung konnte nicht geladen werden. Lade die Seite neu oder versuche es erneut.";
        return;
      }
      await operation(provider);
    } catch (error) {
      message.textContent = failure(error?.code ?? error?.status);
    } finally {
      password.value = newPassword.value = repeat.value = "";
      setBusy(false);
    }
  }

  /** Describe a failed sign-in. The provider never joins two methods here, and neither does the app. */
  function signInFailure(code) {
    if (code === BLOCKED) return "Dieses Konto ist gesperrt.";
    if (CANCELLED.has(code)) return "Anmeldung abgebrochen. Du kannst es erneut versuchen.";
    if (code === "auth/popup-blocked") {
      return "Das Google-Fenster wurde blockiert. Erlaube Pop-ups oder melde dich per E-Mail an.";
    }
    if (code === "auth/account-exists-with-different-credential") {
      return "Diese Anmeldeart passt nicht zu deinem Konto. Melde dich so an wie bisher.";
    }
    return code === LIMITED || code === "auth/too-many-requests" ? THROTTLED : FAILURE;
  }

  /** Run sign-in, CSRF exchange and cleanup as one action; an unverified account waits instead. */
  async function signIn(getToken, trigger, address = "") {
    await run("Anmeldung läuft …", async (sdk) => {
      let unverified = false;
      let session;
      try {
        const token = await getToken(sdk);
        unverified = token === null;
        if (!unverified) session = await exchangeSession(token);
      } finally {
        if (!unverified) await release(sdk);
      }
      if (!unverified) return activate(session);
      showPending(address);
      message.textContent = `Deine E-Mail-Adresse ist noch nicht bestätigt.${
        resends < RESEND_LIMIT ? "" : ` ${EXHAUSTED}`}`;
    }, signInFailure);
    if (!signedIn && view === "login") trigger.focus();
  }

  /** Describe why no verification mail left. The account exists either way. */
  function mailFailure(code) {
    return code === "auth/too-many-requests"
      ? THROTTLED : "Die E-Mail konnte nicht gesendet werden. Bitte versuche es erneut.";
  }

  /** Correct what the provider refused, without saying more about an existing account. */
  function registerFailure(code) {
    if (WEAK.has(code)) {
      valid([[newPassword, "Dieses Passwort ist zu schwach. Nimm ein längeres mit Buchstaben, Ziffern und Sonderzeichen."]]);
      return "Bitte korrigiere das Passwort.";
    }
    if (code === "auth/invalid-email") {
      valid([[newEmail, EMAIL_HINT]]);
      return "Bitte korrigiere die E-Mail-Adresse.";
    }
    if (code === "auth/email-already-in-use") {
      return "Mit dieser Adresse konnte kein Konto erstellt werden. Melde dich an oder setze dein Passwort zurück.";
    }
    return code === "auth/too-many-requests" ? THROTTLED : "Registrierung fehlgeschlagen. Bitte versuche es erneut.";
  }

  /** Validate locally, create the account once and ask the provider for the verification mail. */
  async function register() {
    if (busy) return;
    const address = newEmail.value.trim();
    const secret = newPassword.value;
    const complete = valid([
      [newEmail, EMAIL.test(address) ? "" : EMAIL_HINT],
      [newPassword, secret.length >= MIN_PASSWORD ? "" : "Das Passwort ist noch zu kurz."],
      [repeat, repeat.value && repeat.value === secret ? "" : "Gib hier dasselbe Passwort noch einmal ein."],
    ]);
    if (!complete) {
      message.textContent = CORRECT;
      return;
    }
    await run("Konto wird erstellt …", async (sdk) => {
      await sdk.register(address, secret);
      showPending(address);
      message.textContent = "E-Mail wird gesendet …";
      await sdk.sendVerification();
      message.textContent = MAIL_SENT;
    }, (code) => (view === "pending" ? mailFailure(code) : registerFailure(code)));
    if (view === "register") {
      ([newEmail, newPassword].find((input) => input.getAttribute("aria-invalid") === "true")
        ?? $("register-submit")).focus();
    }
  }

  /** Request a reset link with one outward answer for known and unknown addresses. */
  async function recover() {
    if (busy) return;
    const address = recoveryEmail.value.trim();
    if (!valid([[recoveryEmail, EMAIL.test(address) ? "" : EMAIL_HINT]])) {
      message.textContent = CORRECT;
      return;
    }
    await run("Anfrage läuft …", async (sdk) => {
      try {
        await sdk.reset(address);
      } catch (error) {
        if (!CONCEALED.has(error?.code)) throw error;
      }
      message.textContent = RECOVERY_SENT;
    }, (code) => (code === "auth/too-many-requests"
      ? THROTTLED : "Die Anfrage ist fehlgeschlagen. Bitte versuche es erneut."));
    $("recovery-submit").focus();
  }

  google.addEventListener("click", () => signIn((sdk) => sdk.google(), google));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const username = email.value;
    const secret = password.value;
    return signIn((sdk) => sdk.password(username, secret), submit, username);
  });
  for (const [id, name] of [["register", "register"], ["forgot", "recovery"],
    ["register-cancel", "login"], ["recovery-cancel", "login"]]) {
    $(id).addEventListener("click", () => {
      if (!busy && !signedIn && configured) show(name);
    });
  }
  views.register.addEventListener("submit", (event) => {
    event.preventDefault();
    return register();
  });
  views.recovery.addEventListener("submit", (event) => {
    event.preventDefault();
    return recover();
  });
  resend.addEventListener("click", async () => {
    if (resends >= RESEND_LIMIT) return;
    await run("E-Mail wird gesendet …", async (sdk) => {
      await sdk.sendVerification();
      resends += 1;
      const left = RESEND_LIMIT - resends;
      message.textContent = `${MAIL_SENT} ${left
        ? `Erneut senden geht noch ${left}-mal.` : EXHAUSTED}`;
    }, mailFailure);
    (resends < RESEND_LIMIT ? resend : back).focus();
  });
  back.addEventListener("click", () => run("", async (sdk) => {
    await release(sdk);
    show("login");
  }, () => FAILURE));
  check.addEventListener("click", async () => {
    await recheck();
    if (signedIn && !$("waiting-text").hidden) message.textContent = STILL_WAITING;
  });
  logout.addEventListener("click", leave);
  retry.addEventListener("click", leave);
  document.addEventListener("visibilitychange", () => (document.visibilityState === "hidden" ? cover() : recheck()));
  addEventListener("pageshow", (event) => {
    if (event.persisted) return recheck();
  });
  addEventListener("pagehide", () => {
    clearInputs();
    cover();
  });

  try {
    const state = await readSession();
    if (state.authenticated) activate(state);
    else message.textContent = configured ? "" : UNAVAILABLE;
  } catch {
    message.textContent = `${UNAVAILABLE} Bitte versuche es erneut.`;
  } finally {
    setBusy(false);
  }
}
