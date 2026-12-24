/**
 * Formulas of `handbook.md` as MathML, which the browser typesets itself. Knows the LaTeX commands the
 * handbook uses; a formula with any other one stays visible as its source.
 */
import { el, mathml } from "./dom.js";

// Decimal comma "0{,}05", command, escaped sign, white space, any other single sign.
const TOKEN = /\d+(?:\{,\}\d+)?|\\[a-zA-Z]+|\\[^a-zA-Z]|\s+|[^]/g;
const LETTERS = {
  "\\alpha": "α", "\\sigma": "σ", "\\tau": "τ", "\\ell": "ℓ",
};
const OPERATORS = {
  "-": "−", "\\cdot": "⋅", "\\le": "≤", "\\ge": "≥", "\\in": "∈", "\\iff": "⟺", "\\wedge": "∧", "\\to": "→",
  "\\pm": "±", "\\dots": "…", "\\#": "#",
};
const DELIMITERS = { "(": "(", ")": ")", "[": "[", "]": "]", "|": "|", "\\{": "{", "\\}": "}" };
const SPACES = { "\\!": "-0.17em", "\\,": "0.17em", "\\;": "0.28em", "\\ ": "0.25em", "\\quad": "1em", "\\qquad": "2em" };
// Their index stands below them in a display formula.
const LIMITS = { "\\sum": "∑", "\\max": "max", "\\min": "min" };
const OPENING = new Set(["(", "[", "{"]);

/** Parse one formula into MathML nodes; throws on a command it does not know. */
function parse(source) {
  const tokens = source.match(TOKEN) ?? [];
  let at = 0;

  /** Skip white space, which means nothing outside of text, and return the next token. */
  function peek() {
    while (/^\s/.test(tokens[at] ?? "")) at += 1;
    return tokens[at];
  }

  /** Consume the next token; `expected` names the only valid one. */
  function next(expected) {
    const token = peek();
    if (token === undefined || (expected && token !== expected)) throw new Error("Unreadable formula");
    at += 1;
    return token;
  }

  /** Read the argument of a text command as written. */
  function words() {
    next("{");
    let text = "";
    while (tokens[at] !== "}") {
      if (at >= tokens.length) throw new Error("Unreadable formula");
      text += tokens[at].replace(/^\\(?=[^a-zA-Z])/, "");
      at += 1;
    }
    at += 1;
    // MathML drops white space at the edges.
    return text.replace(/^\s+|\s+$/g, "\u00a0");
  }

  /** Read one argument: a group in braces or a single atom. */
  function argument() {
    if (peek() !== "{") return atom();
    next();
    const nodes = row("}");
    return nodes.length === 1 ? nodes[0] : mathml("mrow", null, nodes);
  }

  /** Build a bracket or bar; only one of \left and \right grows with its content. */
  function delimiter(token, stretchy) {
    if (!Object.hasOwn(DELIMITERS, token)) throw new Error("Unreadable formula");
    return mathml("mo", { stretchy: String(stretchy), lspace: "0", rspace: "0" }, DELIMITERS[token]);
  }

  /** Read one symbol, number, text, fraction or bracketed part. */
  function atom() {
    const token = next();
    if (/^\d/.test(token)) return mathml("mn", null, token.replace("{,}", ","));
    if (/^[a-zA-Z]$/.test(token)) return mathml("mi", null, token);
    // Upright as in LaTeX; some fallback fonts also lack the slanted capital.
    if (token === "\\Delta") return mathml("mi", { mathvariant: "normal" }, "Δ");
    if (Object.hasOwn(LETTERS, token)) return mathml("mi", null, LETTERS[token]);
    if (Object.hasOwn(SPACES, token)) return mathml("mspace", { width: SPACES[token] });
    if (Object.hasOwn(DELIMITERS, token)) return delimiter(token, false);
    if (Object.hasOwn(OPERATORS, token)) return mathml("mo", null, OPERATORS[token]);
    if (/^[+=<>*/,;:.]$/.test(token)) return mathml("mo", null, token);
    if (token === "\\sum") return mathml("mo", null, LIMITS[token]);
    if (Object.hasOwn(LIMITS, token)) return mathml("mi", null, LIMITS[token]);
    if (token === "\\text") return mathml("mtext", null, words());
    // Upright also when it is a single letter, such as the unit W.
    if (token === "\\mathrm") return mathml("mi", { mathvariant: "normal" }, words());
    if (token === "\\operatorname") return mathml("mi", null, words());
    if (token === "\\ln") return [mathml("mi", null, "ln"), mathml("mspace", { width: "0.17em" })];
    if (token === "\\sqrt") return mathml("msqrt", null, argument());
    if (token === "\\bar") return mathml("mover", { accent: "true" }, argument(), mathml("mo", { stretchy: "false" }, "¯"));
    if (token === "\\frac") return mathml("mfrac", null, argument(), argument());
    if (token === "\\tfrac") return mathml("mstyle", { displaystyle: "false" }, mathml("mfrac", null, argument(), argument()));
    if (token === "{") return mathml("mrow", null, row("}"));
    if (token === "\\left") {
      const open = delimiter(next(), true);
      const inner = row("\\right");
      return mathml("mrow", null, open, inner, delimiter(next(), true));
    }
    throw new Error("Unreadable formula");
  }

  /** Read atoms with their indices up to and including `end`, or to the end of the formula. */
  function row(end) {
    const nodes = [];
    let previous;
    while (peek() !== end) {
      const token = peek();
      let node = atom();
      // A minus after nothing, a relation or an opening bracket is a sign and stands close to its number.
      const signed = previous === undefined || OPENING.has(previous) || Object.hasOwn(OPERATORS, previous) ||
        /^[=<>,;:]$/.test(previous);
      if (token === "-" && signed) node = mathml("mo", { form: "prefix" }, OPERATORS[token]);
      let below;
      let above;
      while (peek() === "_" || peek() === "^") {
        if (next() === "_") below = argument();
        else above = argument();
      }
      if (below || above) {
        const kind = Object.hasOwn(LIMITS, token) ? ["munder", "mover", "munderover"] : ["msub", "msup", "msubsup"];
        node = mathml(kind[below && above ? 2 : above ? 1 : 0], null, node, below, above);
      }
      nodes.push(node);
      if (!Object.hasOwn(SPACES, token)) previous = token;
    }
    if (end !== undefined) next(end);
    return nodes.flat();
  }

  return row(undefined);
}

/**
 * Set a formula within a line of text.
 *
 * @param {string} source LaTeX between the `$`.
 * @returns {Element} `<math>`, or the source as code if it is not readable.
 */
export function inlineFormula(source) {
  try {
    return mathml("math", null, parse(source));
  } catch {
    return el("code", null, source);
  }
}

/**
 * Set a formula of its own. Its parts between `\qquad` may stand below each other on a phone.
 *
 * @param {string} source LaTeX between the lines with `$$`.
 * @returns {Element} Block with one `<math>` per part, or the source as code if it is not readable.
 */
export function displayFormula(source) {
  try {
    return el("div", { class: "formula" }, source.split("\\qquad").map((part) => (
      // Focusable, so a keyboard user can scroll to what is off screen.
      el("div", { tabindex: "0" }, mathml("math", { display: "block" }, parse(part)))
    )));
  } catch {
    return el("pre", null, el("code", null, source));
  }
}
