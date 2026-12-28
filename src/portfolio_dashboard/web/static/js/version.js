/**
 * Reload an open app after a deploy: `/api/version` answers differently once the code changed.
 */
import { api } from "./api.js";

// Version of the files this page runs, from `/assets/<version>/js/version.js`.
const running = /\/assets\/([^/]+)\//.exec(import.meta.url)?.[1];

/**
 * Ask for the version now and regularly; call `reload` once when it differs from the first answer, or when
 * the page itself runs other files than the server has: a tab restored from the browser's memory after a
 * deploy brings its old files along, which never expire.
 *
 * @param {function(): void} reload Reloads the page.
 * @param {number} interval Milliseconds between two requests.
 * @param {string} [assets] Version of the files of this page; unknown below `/static/`.
 */
export function watchVersion(reload, interval = 60_000, assets = running) {
  let loaded = null;
  let reloading = false;
  async function check() {
    let answer;
    try {
      answer = await api("/api/version");
    } catch {
      return; // Server restarting or offline: ask again next time.
    }
    const current = JSON.stringify(answer);
    loaded ??= current;
    // The flag covers a slow request that answers after the reload has started.
    if ((current === loaded && (!assets || answer.assets === assets)) || reloading) return;
    reloading = true;
    clearInterval(timer);
    reload();
  }
  const timer = setInterval(check, interval);
  check();
}
