/**
 * Classic script that runs before the first paint, so a light page never flashes dark.
 * `?theme=light|dark` overrides the stored choice (screenshots); dark is the default.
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
