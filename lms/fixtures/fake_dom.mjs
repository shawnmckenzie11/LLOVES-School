// Minimal DOM for node tests of the Lesson Slides panel (no jsdom in repo).
class ClassList {
  constructor(el) { this.el = el; this.set = new Set(); }
  add(...n) { n.forEach((x) => this.set.add(x)); }
  remove(...n) { n.forEach((x) => this.set.delete(x)); }
  contains(n) { return this.set.has(n); }
  toggle(n, on) { if (on ?? !this.set.has(n)) this.set.add(n); else this.set.delete(n); }
}
export class FakeEl {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.children = []; this.parentElement = null; this.attrs = {}; this.listeners = {};
    this.classList = new ClassList(this); this.style = {}; this.dataset = {};
    this._text = ""; this.hidden = false; this.open = false; this.value = ""; this.checked = false;
    this.width = 0; this.height = 0;
    this._innerHTML = "";
  }
  get innerHTML() { return this._innerHTML; }
  set innerHTML(html) {
    this._innerHTML = String(html);
    this.children = [];
  }
  querySelector(sel) {
    const tool = String(sel).match(/data-tool="([^"]+)"/)?.[1];
    if (!tool || !this._innerHTML.includes(`data-tool="${tool}"`)) {
      return null;
    }
    const el = new FakeEl("button");
    el.dataset.tool = tool;
    el.setAttribute("data-tool", tool);
    return el;
  }
  get className() { return [...this.classList.set].join(" "); }
  set className(v) { this.classList.set = new Set(String(v).split(/\s+/).filter(Boolean)); }
  get id() { return this.attrs.id || ""; }
  set id(v) { this.attrs.id = v; }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(""); }
  set textContent(v) { this._text = String(v); this.children = []; }
  append(...nodes) { nodes.forEach((n) => this.appendChild(n)); }
  appendChild(n) { if (typeof n === "string") { n = new FakeText(n); } n.parentElement = this; this.children.push(n); return n; }
  replaceChildren(...nodes) { this.children = []; this._text = ""; this.append(...nodes); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(t, fn) { (this.listeners[t] ||= []).push(fn); }
  removeEventListener(t, fn) { this.listeners[t] = (this.listeners[t] || []).filter((f) => f !== fn); }
  dispatch(t, ev = {}) { for (const fn of this.listeners[t] || []) fn({ target: this, preventDefault() {}, stopPropagation() {}, ...ev }); }
  click() { this.dispatch("click"); }
  contains(n) { for (let x = n; x; x = x.parentElement) if (x === this) return true; return false; }
  closest() { return null; }
  getContext() { return null; }
  getBoundingClientRect() { return { left: 0, top: 0, bottom: 0, width: 800, height: 600 }; }
  showModal() { this.open = true; }
  close() { this.open = false; this.dispatch("close"); }
  all(pred, out = []) { for (const c of this.children) { if (c instanceof FakeEl) { if (pred(c)) out.push(c); c.all(pred, out); } } return out; }
}
class FakeText { constructor(t) { this.textContent = t; this.parentElement = null; } }
export class FakeDialog extends FakeEl {}
export function installDom() {
  const body = new FakeEl("body");
  const document = {
    body,
    activeElement: null,
    createElement: (tag) => (tag === "dialog" ? new FakeDialog(tag) : new FakeEl(tag)),
    createElementNS: (_ns, tag) => new FakeEl(tag),
    createTextNode: (t) => new FakeText(t),
    getElementById: (id) => body.all((e) => e.id === id)[0] || null,
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener() {},
  };
  Object.assign(globalThis, {
    document,
    window: globalThis,
    HTMLElement: FakeEl,
    HTMLDialogElement: FakeDialog,
    HTMLInputElement: class {},
    HTMLTextAreaElement: class {},
    HTMLCanvasElement: FakeEl,
    Node: FakeEl,
    Image: class { set src(_v) {} },
  });
  return document;
}
