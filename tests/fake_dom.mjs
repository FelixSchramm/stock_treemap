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
    for (const node of added) node.parent = this;
    this.children.push(...added);
  }

  replaceChildren(...nodes) {
    for (const child of this.children) child.parent = null;
    this.children = [];
    this.append(...nodes);
  }

  // As in the browser: whether the node still hangs below the page, which a test marks with `page`.
  get isConnected() {
    return this.page === true || Boolean(this.parent?.isConnected);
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

globalThis.document = {
  querySelector: () => null,
  createElement: (tag) => new Element(tag),
  createElementNS: (namespace, tag) => new Element(tag),
};
