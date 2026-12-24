/**
 * DOM builder, the only way browser code creates markup: elements and text nodes, never parsed HTML.
 */

const URL_ATTRS = new Set(["href", "src"]);
const SVG_NAMESPACE = "http://www.w3.org/2000/svg";
const MATH_NAMESPACE = "http://www.w3.org/1998/Math/MathML";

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
 * Create one HTML element.
 *
 * @param {string} tag Tag name.
 * @param {?object} attrs Attributes. `on<event>` adds a listener; `null`, `undefined` and `false` are
 *   left out; `true` sets a bare attribute such as `hidden`.
 * @param {...*} children Nodes, strings and numbers, also nested in arrays; `null`, `undefined` and
 *   `false` are left out.
 * @returns {Element} New element.
 */
export function el(tag, attrs, ...children) {
  return fill(document.createElement(tag), attrs, children);
}

/**
 * Create one SVG element; the browser draws it only in the SVG namespace. Same rules as `el()`.
 *
 * @param {string} tag Tag name.
 * @param {?object} attrs Attributes.
 * @param {...*} children Nodes, strings and numbers.
 * @returns {Element} New element.
 */
export function svg(tag, attrs, ...children) {
  return fill(document.createElementNS(SVG_NAMESPACE, tag), attrs, children);
}

/**
 * Create one MathML element; the browser typesets it only in the MathML namespace. Same rules as `el()`.
 *
 * @param {string} tag Tag name.
 * @param {?object} attrs Attributes.
 * @param {...*} children Nodes, strings and numbers.
 * @returns {Element} New element.
 */
export function mathml(tag, attrs, ...children) {
  return fill(document.createElementNS(MATH_NAMESPACE, tag), attrs, children);
}

/** Set attributes, listeners and children of a new element by the rules of `el()`. */
function fill(node, attrs, children) {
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
