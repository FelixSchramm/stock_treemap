/**
 * DOM builder, the only way browser code creates markup: elements and text nodes, never parsed HTML.
 */

const URL_ATTRS = new Set(["href", "src"]);

/**
 * Tell whether a link target is http(s) or relative; provider data may carry `javascript:` URLs.
 *
 * @param {string} url Link target.
 * @returns {boolean} Whether the browser may follow it.
 */
function isWebUrl(url) {
  try {
    return ["http:", "https:"].includes(new URL(url, "http://relative.invalid/").protocol);
  } catch {
    return false;
  }
}

/**
 * Create one element.
 *
 * @param {string} tag Tag name.
 * @param {?object} attrs Attributes. `on<event>` adds a listener; `null`, `undefined` and `false` are
 *   left out; `true` sets a bare attribute such as `hidden`.
 * @param {...*} children Nodes, strings and numbers, also nested in arrays; `null`, `undefined` and
 *   `false` are left out.
 * @returns {Element} New element.
 */
export function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs ?? {})) {
    if (value === null || value === undefined || value === false) continue;
    // Listeners only: a string can never turn into an inline handler.
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (!URL_ATTRS.has(name) || isWebUrl(value)) node.setAttribute(name, value === true ? "" : value);
  }
  // append() turns strings into text nodes, so markup inside data stays literal text.
  node.append(...children.flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false));
  return node;
}
