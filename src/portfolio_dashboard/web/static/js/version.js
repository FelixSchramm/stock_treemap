/**
 * Reload an open app after a deploy: `/api/version` answers differently once the code changed.
 */
import { api } from "./api.js";

/**
 * Ask for the version now and regularly; call `reload` once when it differs from the first answer.
 *
 * @param {function(): void} reload Reloads the page.
 * @param {number} interval Milliseconds between two requests.
 */
export function watchVersion(reload, interval = 60_000) {
  let loaded = null;
  let reloading = false;
  async function check() {
    let current;
    try {
      current = JSON.stringify(await api("/api/version"));
    } catch {
      return; // Server restarting or offline: ask again next time.
    }
    loaded ??= current;
    // The flag covers a slow request that answers after the reload has started.
    if (current === loaded || reloading) return;
    reloading = true;
    clearInterval(timer);
    reload();
  }
  const timer = setInterval(check, interval);
  check();
}
