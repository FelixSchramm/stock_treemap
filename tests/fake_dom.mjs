// Minimal stand-in for the browser DOM: node and bun have none, and the repo ships no npm packages.
// It never parses markup, so data stays text unless the code under test creates elements itself.
// JSON.stringify(element) yields {tag, attributes, children}; a text node is a plain string.

class Text {
  constructor(data) {
    this.data = data;
  }

  toJSON() {
    return this.data;
  }
}

class Element {
  constructor(tag) {
    this.tag = tag;
    this.attributes = {};
    this.listeners = {};
    this.children = [];
    this.style = {};
  }

  setAttribute(name, value) {
    this.attributes[name] = String(value);
  }

  getAttribute(name) {
    return this.attributes[name] ?? null;
  }

  removeAttribute(name) {
    delete this.attributes[name];
  }

  addEventListener(type, listener) {
    this.listeners[type] = listener;
  }

  append(...nodes) {
    const added = nodes.map((node) => (typeof node === "object" ? node : new Text(String(node))));
    for (const node of added) {
      // As in the browser a node has one parent: appending it again moves it.
      if (node.parent) node.parent.children = node.parent.children.filter((child) => child !== node);
      node.parent = this;
    }
    this.children.push(...added);
  }

  replaceChildren(...nodes) {
    for (const child of this.children) child.parent = null;
    this.children = [];
    this.append(...nodes);
  }

  // Elements only. As in the browser nothing happens without a parent.
  before(...nodes) {
    if (!this.parent) return;
    for (const node of nodes) node.parent = this.parent;
    this.parent.children.splice(this.parent.children.indexOf(this), 0, ...nodes);
  }

  // As in the browser: whether the node still hangs below the page, which a test marks with `page`.
  get isConnected() {
    return this.page === true || Boolean(this.parent?.isConnected);
  }

  // Popover API: "beforetoggle" is fired at once, as in the browser.
  showPopover() {
    this.listeners.beforetoggle?.({ newState: "open" });
    this.open = true;
  }

  hidePopover() {
    this.listeners.beforetoggle?.({ newState: "closed" });
    this.open = false;
  }

  // Only a tag name or one class, the selectors the code under test asks for.
  closest(selector) {
    const hit = selector.startsWith(".")
      ? (this.attributes.class ?? "").split(" ").includes(selector.slice(1))
      : this.tag === selector;
    return hit ? this : this.parent?.closest(selector) ?? null;
  }

  // A test sets `rect` where the position matters.
  getBoundingClientRect() {
    return { top: 0, left: 0, bottom: 0, right: 0, width: 0, height: 0, ...this.rect };
  }

  focus() {
    globalThis.document.activeElement = this;
  }

  scrollIntoView() {
    this.scrolled = true;
  }

  contains(node) {
    return this === node || this.children.some((child) => child === node || child.contains?.(node));
  }

  toJSON() {
    return { tag: this.tag, attributes: this.attributes, children: this.children };
  }
}

// Only the wiring: a test that changed the page reports it itself with `observed.callback()`.
globalThis.MutationObserver = class {
  constructor(callback) {
    this.callback = callback;
  }

  observe(target, options) {
    globalThis.observed = { target, options, callback: this.callback };
  }
};

// Window events: a test reads the handlers from `windowListeners`.
globalThis.windowListeners = {};
globalThis.addEventListener = (type, listener) => {
  globalThis.windowListeners[type] = listener;
};

globalThis.document = {
  body: new Element("body"),
  documentElement: {},
  listeners: {},
  addEventListener(type, listener) {
    this.listeners[type] = listener;
  },
  querySelector: () => null,
  createElement: (tag) => new Element(tag),
  createElementNS: (namespace, tag) => new Element(tag),
};
