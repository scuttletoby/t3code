// A small stand-in for a browser, just enough to run form.html's own script under Node (no packages): a tiny HTML
// parser for the page's fixed markup, elements with attributes, properties and events, shared localStorage and a
// per-tab sessionStorage, and downloads captured as text. Not a general DOM.
import * as NodeCrypto from "node:crypto";
import * as NodeVM from "node:vm";

const VOID = new Set(["meta", "input", "img", "br", "link"]);
const RAW = new Set(["script", "style"]);

class Node {
  constructor(tag, attrs = {}) {
    this.tagName = tag.toUpperCase();
    this.attrs = { ...attrs };
    this.children = [];
    this.parent = null;
    this.listeners = {};
    this.style = {};
    this.value = attrs.value ?? "";
    this.checked = "checked" in attrs;
    this.hidden = "hidden" in attrs;
    this.disabled = "disabled" in attrs;
    this.open = false;
    this.text = null; // a text node's text
  }
  get id() {
    return this.attrs.id;
  }
  get className() {
    return this.attrs.class ?? "";
  }
  set className(v) {
    this.attrs.class = v;
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k === "hidden") this.hidden = true;
    if (k === "disabled") this.disabled = true;
    if (k === "value") this.value = String(v);
  }
  getAttribute(k) {
    return this.attrs[k] ?? null;
  }
  append(...kids) {
    for (const k of kids) {
      const n = typeof k === "string" ? textNode(k) : k;
      if (n.parent) n.remove();
      n.parent = this;
      this.children.push(n);
    }
  }
  replaceChildren(...kids) {
    for (const c of this.children) c.parent = null;
    this.children = [];
    this.append(...kids);
  }
  remove() {
    if (!this.parent) return;
    this.parent.children = this.parent.children.filter((c) => c !== this);
    this.parent = null;
  }
  get textContent() {
    return this.text ?? this.children.map((c) => c.textContent).join("");
  }
  set textContent(v) {
    this.replaceChildren(String(v));
  }
  addEventListener(type, fn) {
    (this.listeners[type] ??= []).push(fn);
  }
  dispatch(type, extra = {}) {
    const ev = { type, target: this, preventDefault() {}, ...extra };
    for (const fn of this.listeners[type] ?? []) fn(ev);
  }
  click() {
    this.dispatch("click");
    if (this.tagName === "A" && this.attrs.download) this.ownerPage.downloads.push(this.attrs);
  }
  select() {}
  focus() {}
  setPointerCapture() {}
  getBoundingClientRect() {
    return {
      left: 0,
      top: 0,
      width: Number(this.attrs.width) || 100,
      height: Number(this.attrs.height) || 100,
    };
  }
  *walk() {
    yield this;
    for (const c of this.children) yield* c.walk();
  }
  querySelectorAll(sel) {
    // Only what the page uses: tag[attr=value], tag, #id.
    const m = /^(\w+)?(?:\[(\w+)=([\w-]+)\])?$|^#([\w-]+)$/.exec(sel);
    if (!m) throw new Error(`fake page: selector ${sel} not supported`);
    const [, tag, k, v, id] = m;
    return [...this.walk()].filter(
      (n) =>
        n.text === null &&
        (id ? n.id === id : (!tag || n.tagName === tag.toUpperCase()) && (!k || n.attrs[k] === v)),
    );
  }
  querySelector(sel) {
    return this.querySelectorAll(sel)[0] ?? null;
  }
}

function textNode(text) {
  const n = new Node("#text");
  n.text = text;
  return n;
}

const unescape = (s) =>
  s
    .replace(/&quot;/g, '"')
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&amp;/g, "&");

// The page's markup: tags with quoted or bare attributes, text, and raw script/style bodies.
function parse(html, root) {
  let cur = root;
  let i = 0;
  while (i < html.length) {
    if (html.startsWith("<!", i)) {
      i = html.indexOf(">", i) + 1;
      continue;
    }
    if (html.startsWith("</", i)) {
      const end = html.indexOf(">", i);
      const tag = html
        .slice(i + 2, end)
        .trim()
        .toUpperCase();
      while (cur !== root && cur.tagName !== tag) cur = cur.parent;
      if (cur !== root) cur = cur.parent;
      i = end + 1;
      continue;
    }
    if (html[i] === "<") {
      const end = html.indexOf(">", i);
      const inner = html.slice(i + 1, end);
      const tag = /^[\w-]+/.exec(inner)[0].toLowerCase();
      const attrs = {};
      for (const a of inner.slice(tag.length).matchAll(/([\w-]+)(?:="([^"]*)")?/g)) {
        attrs[a[1]] = a[2] === undefined ? "" : unescape(a[2]);
      }
      const n = new Node(tag, attrs);
      cur.append(n);
      i = end + 1;
      if (RAW.has(tag)) {
        const close = html.indexOf(`</${tag}>`, i);
        n.append(html.slice(i, close));
        i = close + tag.length + 3;
      } else if (!VOID.has(tag)) {
        cur = n;
      }
      continue;
    }
    const next = html.indexOf("<", i);
    const text = html.slice(i, next === -1 ? html.length : next);
    if (text.trim()) cur.append(unescape(text));
    i = next === -1 ? html.length : next;
  }
}

export class Storage {
  constructor() {
    this.map = new Map();
  }
  getItem(k) {
    return this.map.has(k) ? this.map.get(k) : null;
  }
  setItem(k, v) {
    this.map.set(k, String(v));
  }
  removeItem(k) {
    this.map.delete(k);
  }
  key(i) {
    return [...this.map.keys()][i] ?? null;
  }
  get length() {
    return this.map.size;
  }
}

// Opens the page: runs its inline script against the given storages (the same localStorage across loads is one
// browser; the same sessionStorage is a reload of the same tab). confirm() answers `confirmWith`.
export function openPage(html, { localStorage, sessionStorage, confirmWith = true }) {
  const page = { downloads: [], blobs: new Map(), confirms: [] };
  const docRoot = new Node("#document");
  parse(html, docRoot);
  for (const n of docRoot.walk()) n.ownerPage = page;
  const body = docRoot.querySelector("body");
  const document = {
    body,
    getElementById: (id) => docRoot.querySelector(`#${id}`),
    querySelectorAll: (sel) => docRoot.querySelectorAll(sel),
    querySelector: (sel) => docRoot.querySelector(sel),
    createElement: (tag) => Object.assign(new Node(tag), { ownerPage: page }),
    createTextNode: (t) => textNode(t),
  };
  class Blob {
    constructor(parts) {
      this.text = parts.join("");
    }
    get size() {
      return this.text.length;
    }
  }
  const URL = {
    createObjectURL: (blob) => {
      const href = `blob:${page.blobs.size + 1}`;
      page.blobs.set(href, blob.text);
      return href;
    },
    revokeObjectURL: () => {},
  };
  const context = {
    document,
    localStorage,
    sessionStorage,
    Blob,
    URL,
    crypto: NodeCrypto.webcrypto,
    navigator: { clipboard: { writeText: async () => {} } },
    confirm: (msg) => {
      page.confirms.push(msg);
      return confirmWith;
    },
    console,
  };
  context.window = context;
  NodeVM.createContext(context);
  for (const s of docRoot.querySelectorAll("script")) {
    if (s.attrs.type) continue; // data, not code
    NodeVM.runInContext(s.textContent, context);
  }
  page.document = document;
  page.byId = (id) => document.getElementById(id);
  page.all = (sel) => document.querySelectorAll(sel);
  // The text of each file saved so far, in order.
  page.saved = () =>
    page.downloads.map((d) => ({ name: d.download, text: page.blobs.get(d.href) }));
  return page;
}
