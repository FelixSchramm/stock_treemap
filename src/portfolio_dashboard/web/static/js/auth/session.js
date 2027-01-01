/** Same-origin browser session protocol, independent of the identity provider. */

import { api, post } from "../api.js";

const SESSION = "/api/auth/session";

/** Read the current proof and authorization, without caching an answer. */
export async function readSession() {
  const state = await api(SESSION);
  if (typeof state?.authenticated !== "boolean" || typeof state.owner !== "boolean"
      || typeof state.csrf_token !== "string" || !state.csrf_token) {
    throw new Error("Invalid session status");
  }
  return state;
}

/** Exchange a fresh ID token against the latest proof, with the token only in the POST body. */
export async function exchangeSession(token) {
  const state = await readSession();
  const session = await post(SESSION, { id_token: token }, { "X-CSRF-Token": state.csrf_token });
  if (session?.authenticated !== true) throw new Error("Invalid session exchange");
  return session;
}

/** End the server session. Resolves only once the server has confirmed it. */
export async function signOut() {
  const state = await readSession();
  await post("/api/auth/logout", {}, { "X-CSRF-Token": state.csrf_token });
}
