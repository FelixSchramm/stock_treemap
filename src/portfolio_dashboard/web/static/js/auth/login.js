/** Public sign-in controls and state. Branding, provider settings and destinations belong to the host. */

import { loadFirebase } from "./firebase.js";
import { exchangeSession, readSession } from "./session.js";

const CANCELLED = new Set(["auth/popup-closed-by-user", "auth/cancelled-popup-request"]);
const FAILURE = "Anmeldung fehlgeschlagen. Bitte versuche es erneut.";
const UNAVAILABLE = "Anmeldung derzeit nicht verfügbar.";

/** Wire the host's labeled form. Only one provider operation and exchange may be pending. */
export async function mountLogin(panel, onSession, loadProvider = loadFirebase) {
  const { project, apiKey } = panel.dataset;
  const configured = Boolean(project && apiKey);
  const actions = document.getElementById("auth-actions");
  const form = document.getElementById("auth-form");
  const google = document.getElementById("auth-google");
  const submit = document.getElementById("auth-submit");
  const email = document.getElementById("auth-email");
  const password = document.getElementById("auth-password");
  const message = document.getElementById("auth-message");
  let busy = true;
  let signedIn = false;
  let provider;

  /** Keep accessible status outside the busy controls so updates are announced immediately. */
  function setBusy(value) {
    busy = value;
    actions.setAttribute("aria-busy", String(value));
    google.disabled = submit.disabled = value || signedIn || !configured;
  }

  /** Hand the confirmed session to the host once the provider state is gone. */
  function activate(session) {
    signedIn = true;
    actions.hidden = true;
    document.getElementById("auth-heading").textContent = "Angemeldet";
    message.textContent = onSession(session);
  }

  /** Run sign-in, CSRF exchange and cleanup as one action. */
  async function signIn(getToken, trigger) {
    if (busy || signedIn || !configured) return;
    setBusy(true);
    message.textContent = "Anmeldung läuft …";
    try {
      try {
        provider ??= await loadProvider({ project, apiKey });
      } catch {
        message.textContent = "Anmeldung konnte nicht geladen werden. Lade die Seite neu oder versuche es erneut.";
        return;
      }

      let session;
      try {
        session = await exchangeSession(await getToken(provider));
      } finally {
        await provider.clear().catch(() => {
          // A new document also clears the in-memory SDK if sign-out fails.
          location.reload();
          throw new Error("Provider sign-out failed");
        });
      }
      activate(session);
    } catch (error) {
      if (CANCELLED.has(error?.code)) {
        message.textContent = "Anmeldung abgebrochen. Du kannst es erneut versuchen.";
      } else if (error?.code === "auth/popup-blocked") {
        message.textContent = "Das Google-Fenster wurde blockiert. Erlaube Pop-ups oder melde dich per E-Mail an.";
      } else {
        message.textContent = FAILURE;
      }
    } finally {
      password.value = "";
      setBusy(false);
      if (!signedIn) trigger.focus();
    }
  }

  google.addEventListener("click", () => signIn((sdk) => sdk.google(), google));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const username = email.value;
    const secret = password.value;
    return signIn((sdk) => sdk.password(username, secret), submit);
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
