/** Stock Tree public entry. Only the server session can send a visitor to the owner dashboard; every
 * other account stays here, in its own still empty area. */

import { mountLogin } from "./auth/login.js";
import { resumeView } from "./router.js";

const panel = document.getElementById("auth-login");
await mountLogin(panel, (session) => {
  if (session.owner === true && panel.dataset.dashboard === "true") {
    location.replace(`/dashboard${resumeView(location.hash)}`);
    return "Depot wird geöffnet …";
  }
  // A pasted private address is not a place of this account.
  history.replaceState(null, "", location.pathname);
  return "";
});
