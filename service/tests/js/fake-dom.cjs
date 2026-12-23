// SPDX-License-Identifier: GPL-3.0-or-later
// A DOM with just what the page and Konfusion's kit use (from Konfusion's own tests).
"use strict";

class FakeElement extends EventTarget {
  constructor(tag, doc) {
    super();
    Object.assign(this, { tagName: tag.toUpperCase(), ownerDocument: doc, children: [], parent: null,
      attributes: {}, dataset: {}, style: {}, hidden: false, disabled: false, checked: false,
      className: "", value: "", tabIndex: 0, scrollTop: 0, clientHeight: 0, scrollHeight: 0, src: "" });
    this.own = "";
    // Not listed when an element is printed: a failed assert.equal of two elements prints both,
    // and through these that is the whole page each time, with a line by line comparison that
    // takes gigabytes.
    for (const name of ["ownerDocument", "parent", "children"]) {
      Object.defineProperty(this, name, { enumerable: false });
    }
  }

  get textContent() { return this.own + this.children.map((c) => c.textContent).join(""); }
  set textContent(text) { this.replaceChildren(); this.own = String(text); }
  get id() { return this.attributes.id || ""; }
  get type() { return this.attributes.type || ""; }
  get classList() {
    const names = () => this.className.split(" ").filter(Boolean);
    return { contains: (n) => names().includes(n),
             toggle: (n, on) => { this.className = names().filter((x) => x !== n).concat(on ? [n] : []).join(" "); } };
  }

  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name === "class") this.className = String(value);
    if (name === "value") this.value = String(value);
  }
  getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; }
  removeAttribute(name) { delete this.attributes[name]; if (name === "src") this.src = ""; }

  append(...nodes) {
    for (const n of nodes) { n.remove(); n.parent = this; this.children.push(n); }
  }
  insertBefore(node, next) {
    node.remove();
    node.parent = this;
    this.children.splice(next ? this.children.indexOf(next) : this.children.length, 0, node);
  }
  remove() {
    if (!this.parent) return;
    // As in a browser: what is taken out of the page, or moved in it, loses the focus.
    if (this.contains(this.ownerDocument.activeElement)) this.ownerDocument.activeElement = null;
    this.parent.children = this.parent.children.filter((c) => c !== this);
    this.parent = null;
  }
  replaceChildren(...nodes) {
    this.own = "";
    for (const c of [...this.children]) c.remove();
    this.append(...nodes);
  }
  contains(node) { return node === this || this.children.some((c) => c.contains(node)); }

  // "tag", ".class", "#id", "a b" and "a, b"
  matches(simple) {
    const m = simple.match(/^([a-z0-9]*)(?:#([\w-]+))?(?:\.([\w-]+))?$/i);
    return !!m && (!m[1] || this.tagName === m[1].toUpperCase()) && (!m[2] || this.id === m[2])
      && (!m[3] || this.classList.contains(m[3]));
  }
  all() { return this.children.flatMap((c) => [c, ...c.all()]); }
  querySelectorAll(selector) {
    return this.all().filter((el) => selector.split(",").some((one) => {
      const names = one.trim().split(/\s+/);
      if (!el.matches(names.pop())) return false;
      for (let up = el.parent; names.length && up; up = up.parent) if (up.matches(names.at(-1))) names.pop();
      return !names.length;
    }));
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }

  focus() { this.ownerDocument.activeElement = this; }
  blur() { this.ownerDocument.activeElement = null; }
  scrollIntoView() {}
  click() { if (!this.disabled) this.say("click"); }
  say(type, more = {}) { this.dispatchEvent(Object.assign(new Event(type, { cancelable: true }), more)); }
}

function fakeDocument() {
  const doc = Object.assign(new EventTarget(), { visibilityState: "visible", activeElement: null });
  doc.createElement = (tag) => new FakeElement(tag, doc);
  doc.createElementNS = (ns, tag) => new FakeElement(tag, doc);
  doc.createTextNode = (text) => Object.assign(new FakeElement("text", doc), { own: text });
  doc.body = doc.createElement("body");
  doc.querySelectorAll = (s) => doc.body.querySelectorAll(s);
  doc.querySelector = (s) => doc.body.querySelector(s);
  doc.getElementById = (id) => doc.querySelector("#" + id);
  return doc;
}

module.exports = { fakeDocument };
