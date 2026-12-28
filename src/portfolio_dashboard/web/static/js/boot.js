/**
 * Classic script that runs before the first paint, so a light page never flashes dark.
 * `?theme=light|dark` overrides the stored choice (screenshots); dark is the default.
 * It also reloads a page whose scripts are missing after an update.
 */
{
  const known = (theme) => (theme === "light" || theme === "dark" ? theme : null);
  let stored = null;
  try {
    stored = localStorage.getItem("theme");
  } catch {
    // Storage blocked: fall back to the default.
  }
  const requested = new URLSearchParams(location.search).get("theme");
  document.documentElement.dataset.theme = known(requested) ?? known(stored) ?? "dark";
}

// The page names its scripts by the version of their content. If the server is updated just between the two,
// they are gone and the page would stay blank: load it again, but not a second time.
addEventListener("error", ({ target }) => {
  if (target.tagName === "SCRIPT" && performance.getEntriesByType("navigation")[0]?.type !== "reload") {
    location.reload();
  }
}, true);
