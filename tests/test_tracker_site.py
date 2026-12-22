"""Tracker mode in the website (TRACKER_SPEC 4, 5.1-5.4, 12; milestone T4).

Offline. Static checks of site/tracker.js and app.js, the local server's page
and CSP (create_app + TestClient), and -- when Node.js is on PATH -- the pure
helpers of tracker.js / app.js plus two runs of the real index.html + app.js
(+ tracker.js) in a small fake DOM:

- without window.TRACKER: only data/jobs.json and data/status.json are
  fetched, no script is added, no tracker UI appears, the public marks work;
- with window.TRACKER: every /api call carries X-Tracker-Token, the status
  column replaces the marks, Saved / Applied / search / attention / detail /
  repost link / Quit go through the API as documented in apptracker/api.py.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

SITE = Path(__file__).resolve().parent.parent / "site"
HTML = (SITE / "index.html").read_text(encoding="utf-8")
APP_JS = (SITE / "app.js").read_text(encoding="utf-8")
TRACKER_JS = (SITE / "tracker.js").read_text(encoding="utf-8")
CSS = (SITE / "style.css").read_text(encoding="utf-8")
NODE = shutil.which("node")


def _node_major() -> int:
    """Node's major version, 0 when missing or unreadable."""
    if NODE is None:
        return 0
    try:
        out = subprocess.run([NODE, "--version"], capture_output=True, text=True, timeout=30).stdout
        return int(re.match(r"v(\d+)", out.strip()).group(1))
    except (OSError, subprocess.SubprocessError, AttributeError, ValueError):
        return 0


# Node 20+: the tests use the global File, Blob, FormData and URL.createObjectURL.
needs_node = pytest.mark.skipif(_node_major() < 20, reason="Node.js 20 or newer not installed")
TOKEN = "test-token-" + "k" * 40


def _code(js: str) -> str:
    """JS without comment lines (doc comments mention the APIs we forbid)."""
    return "\n".join(line for line in js.splitlines()
                     if not line.strip().startswith(("*", "//", "/*")))


# ---------------------------------------------------------------- static checks

def test_tracker_js_uses_no_html_injection_or_inline_code():
    code = _code(TRACKER_JS)
    for api in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                "new Function", "setTimeout(\"", "setTimeout('", "DOMParser",
                "createContextualFragment", "srcdoc"):
        assert api not in code, f"tracker.js uses {api}"
    # CSP: no inline event handlers or style attributes built from strings
    assert not re.search(r"setAttribute\(\s*[\"']on", code)
    assert not re.search(r"setAttribute\(\s*[\"']style", code)
    assert not re.search(r"\.on[a-z]+\s*=", code), "use addEventListener"
    assert "cssText" not in code


def test_tracker_js_talks_only_to_its_api():
    code = _code(TRACKER_JS)
    fetches = re.findall(r"\bfetch\(([^,)]+)", code)
    assert fetches == ["cfg.apiBase + path"], fetches        # one wrapper, always the API base
    assert code.count('"X-Tracker-Token": cfg.token') == 1
    assert "include_cv" not in code                         # CV-text search is a later feature
    assert "XMLHttpRequest" not in code and "sendBeacon" not in code and "WebSocket" not in code
    for url in re.findall(r"https?://[A-Za-z0-9][\w.-]*[^\s\"']*", code):
        # an example in a message, and the published site's address (only shown and saved;
        # the page loads from it through app.js loadJobsFrom, without the token)
        assert url.startswith("http://127.0.0.1") or url == "https://nguyendangdrexel.github.io/semi-jobs/", url
    assert "localStorage" not in code                        # personal data stays on the server


def test_tracker_view_names_are_registered():
    code = _code(TRACKER_JS)
    registered = set(re.findall(r'views\.set\("([a-z]+)"', code))
    registered |= set(re.findall(r'addView\("([a-z]+)"', code))
    assert registered == {"jobs", "applications", "app", "cvs", "settings"}
    used = set(re.findall(r'current\.view [!=]== "([a-z]+)"', code))
    used |= set(re.findall(r'(?:navigate|showView)\("([a-z]+)"', code))
    used |= set(re.findall(r'view: "([a-z]+)"', code))
    assert used and used <= registered, used - registered


def test_app_js_loads_tracker_only_in_tracker_mode():
    code = _code(APP_JS)
    assert code.count('"tracker.js"') == 1
    assert 'const TRACKER_SCRIPT = "tracker.js";' in code
    assert code.count("enterTrackerMode()") == 2              # definition + one guarded call
    assert "if (tracker) enterTrackerMode();" in code
    assert "tracker = trackerConfig(" in code
    # app.js itself never calls the tracker API
    assert "/api" not in code.replace('t.apiBase === undefined ? "/api"', "").replace(
        'base.replace(/\\/+$/, "") || "/api"', "")
    for url in re.findall(r"fetch\(([^,)]+)", code):
        assert url.strip() == "url"


def test_index_html_has_export_button_and_no_tracker_markup():
    assert 'id="export-marks"' in HTML and "Export my marks" in HTML
    assert "tracker.js" not in HTML and "window.TRACKER" not in HTML
    assert 'class="tr-' not in HTML and "tr-" not in re.sub(r'(?:th|tr|td|str)', "", "")
    ids = set(re.findall(r'\bid="([\w-]+)"', HTML))
    made = set(re.findall(r'\.id = "([\w-]+)"', TRACKER_JS))
    made |= set(re.findall(r'field\([^;]*?"(tr-[\w-]+)"', TRACKER_JS))
    assert made and all(i.startswith("tr-") for i in made), made
    assert not (made & ids), made & ids


def test_tracker_styles_present():
    assert ".tracker-mode" in CSS and ".tr-dialog" in CSS and ".tr-drag" in CSS
    assert '.tr-chip[data-status="Interview"]' in CSS
    assert not re.search(r"(?i)@import|url\(\s*['\"]?(https?:)?//", CSS)


# ---------------------------------------------------------------- the local server's page

@pytest.fixture
def local_client(tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from apptracker import settings as st
    from apptracker.api import create_app

    home = tmp_path / "home"
    data = tmp_path / "JobApplications"
    jobs = tmp_path / "jobs"
    home.mkdir()
    jobs.mkdir()
    (jobs / "jobs.json").write_text(json.dumps({"jobs": []}), encoding="utf-8")
    (home / st.SETTINGS_FILE).write_text(json.dumps({"data_folder": str(data),
                                                      "jobs_data_dir": str(jobs)}),
                                          encoding="utf-8")
    app = create_app(port=8766, token=TOKEN, home=home, report_delay=0,
                     jd_fetch=lambda job: {"html": "", "markdown": "x\n", "source": "test"})
    with TestClient(app, base_url="http://127.0.0.1:8766",
                    headers={"X-Tracker-Token": TOKEN}) as client:
        yield client


def _csp(header: str) -> dict[str, list[str]]:
    out = {}
    for part in header.split(";"):
        bits = part.split()
        if bits:
            out[bits[0]] = bits[1:]
    return out


def test_local_index_loads_and_csp_allows_tracker_js(local_client):
    r = local_client.get("/")
    assert r.status_code == 200
    page = r.text
    csp = _csp(r.headers["content-security-policy"])
    m = re.search(r'<script nonce="([^"]+)">window\.TRACKER = (\{.*?\});</script>', page)
    assert m and json.loads(m.group(2))["token"] == TOKEN
    # tracker.js is a same-origin script: allowed by 'self'; nothing inline but the config
    assert "'self'" in csp["script-src"] and f"'nonce-{m.group(1)}'" in csp["script-src"]
    assert not any(v in csp["script-src"] for v in ("'unsafe-inline'", "'unsafe-eval'", "*"))
    assert "'self'" in csp["connect-src"]                       # fetch('/api/...')
    assert csp["frame-src"] == ["blob:"] and csp["object-src"] == ["blob:"]   # PDF from a Blob
    assert "blob:" in csp["img-src"]
    assert len(re.findall(r"<script\b", page)) == 2              # the config + app.js
    js = local_client.get("/tracker.js")
    assert js.status_code == 200
    assert js.headers["content-type"].startswith("text/javascript")
    assert js.content == (SITE / "tracker.js").read_bytes()
    assert js.headers["x-content-type-options"] == "nosniff"
    # the page loads it relative to itself, i.e. from this same origin
    assert local_client.get("/app.js").content == (SITE / "app.js").read_bytes()


def test_api_calls_without_the_token_are_refused(local_client):
    from fastapi.testclient import TestClient
    anon = TestClient(local_client.app, base_url="http://127.0.0.1:8766")
    r = anon.get("/api/applications")
    assert r.status_code == 403 and r.json()["code"] == "bad_token"
    assert anon.get("/tracker.js").status_code == 200             # static files need no token


# ---------------------------------------------------------------- Node: a fake DOM from index.html

class _Tree(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source",
            "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = ["#document", {}, []]
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = [tag, {k: (v if v is not None else "") for k, v in attrs}, []]
        self.stack[-1][2].append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1][2].append([tag, {k: (v if v is not None else "") for k, v in attrs}, []])

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1][2].append(data)


def _page_tree() -> list:
    p = _Tree()
    p.feed(HTML)
    html = [n for n in p.root[2] if isinstance(n, list) and n[0] == "html"]
    assert html, "index.html has no <html>"
    return html[0]


FAKE_DOM = r"""
"use strict";
const BOOL = {hidden: "hidden", disabled: "disabled", multiple: "multiple", required: "required",
              open: "open", readOnly: "readonly"};
const STR = {id: "id", className: "class", title: "title", href: "href", src: "src", type: "type",
             name: "name", target: "target", rel: "rel", download: "download",
             placeholder: "placeholder", accept: "accept", htmlFor: "for",
             autocomplete: "autocomplete", scope: "scope", step: "step", maxLength: "maxlength",
             spellcheck: "spellcheck", lang: "lang"};

class ClassList {
  constructor(el) { this.el = el; }
  _get() { return (this.el.getAttribute("class") || "").split(/\s+/).filter(Boolean); }
  _set(a) { this.el.setAttribute("class", a.join(" ")); }
  add(...c) { const a = this._get(); for (const x of c) if (!a.includes(x)) a.push(x); this._set(a); }
  remove(...c) { this._set(this._get().filter((x) => !c.includes(x))); }
  contains(c) { return this._get().includes(c); }
  toggle(c, force) {
    const want = force === undefined ? !this.contains(c) : Boolean(force);
    if (want) this.add(c); else this.remove(c);
    return want;
  }
}

function parseCompound(s) {
  const out = {tag: null, id: null, classes: [], attrs: [], pseudo: []};
  let i = 0;
  const m0 = /^[a-zA-Z*][\w-]*/.exec(s);
  if (m0) { out.tag = m0[0] === "*" ? null : m0[0].toLowerCase(); i = m0[0].length; }
  while (i < s.length) {
    const rest = s.slice(i);
    let m;
    if ((m = /^#([\w-]+)/.exec(rest))) out.id = m[1];
    else if ((m = /^\.([\w-]+)/.exec(rest))) out.classes.push(m[1]);
    else if ((m = /^\[([\w-]+)(?:=(?:"([^"]*)"|'([^']*)'|([^\]]*)))?\]/.exec(rest))) {
      out.attrs.push([m[1].toLowerCase(), m[2] ?? m[3] ?? m[4] ?? null]);
    } else if ((m = /^:(checked|disabled)/.exec(rest))) out.pseudo.push(m[1]);
    else throw new Error("fake DOM: unsupported selector " + s);
    i += m[0].length;
  }
  return out;
}
function parseSelector(sel) {
  return sel.split(",").map((s) => s.trim()).filter(Boolean)
    .map((s) => s.split(/\s+(?=(?:[^"]*"[^"]*")*[^"]*$)/).map(parseCompound));
}
function matchCompound(el, c) {
  if (!(el instanceof FakeElement)) return false;
  if (c.tag && el.localName !== c.tag) return false;
  if (c.id && el.getAttribute("id") !== c.id) return false;
  for (const k of c.classes) if (!el.classList.contains(k)) return false;
  for (const [n, v] of c.attrs) {
    if (!el.hasAttribute(n)) return false;
    if (v !== null && el.getAttribute(n) !== v) return false;
  }
  for (const p of c.pseudo) {
    if (p === "checked" && !el.checked) return false;
    if (p === "disabled" && !el.disabled) return false;
  }
  return true;
}
function matchComplex(el, parts) {
  if (!matchCompound(el, parts[parts.length - 1])) return false;
  let k = parts.length - 2;
  let n = el.parentNode;
  while (k >= 0 && n) {
    if (matchCompound(n, parts[k])) k--;
    n = n.parentNode;
  }
  return k < 0;
}

class FakeNode {
  constructor(doc) { this.ownerDocument = doc; this.parentNode = null; this.childNodes = []; this.listeners = {}; }
  get firstChild() { return this.childNodes[0] || null; }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] || null; }
  get nextSibling() {
    if (!this.parentNode) return null;
    const s = this.parentNode.childNodes;
    return s[s.indexOf(this) + 1] || null;
  }
  get parentElement() { return this.parentNode instanceof FakeElement ? this.parentNode : null; }
  get isConnected() { let n = this; while (n.parentNode) n = n.parentNode; return n === this.ownerDocument; }
  get children() { return this.childNodes.filter((c) => c instanceof FakeElement); }
  _adopt(child) {
    if (typeof child === "string") child = this.ownerDocument.createTextNode(child);
    if (child instanceof FakeFragment) {
      const kids = child.childNodes.slice();
      child.childNodes = [];
      for (const k of kids) k.parentNode = null;
      return kids;
    }
    if (child.parentNode) child.parentNode.removeChild(child);
    return [child];
  }
  _inserted(kids) {
    for (const k of kids) { k.parentNode = this; this.ownerDocument._onInsert(k); }
    if (this.localName === "select") this._selectedIndex = this._selectedIndex ?? null;
  }
  appendChild(child) { const kids = this._adopt(child); this.childNodes.push(...kids); this._inserted(kids); return child; }
  append(...items) { for (const it of items) this.appendChild(it); }
  insertBefore(child, ref) {
    if (!ref) return this.appendChild(child);
    const kids = this._adopt(child);
    const i = this.childNodes.indexOf(ref);
    this.childNodes.splice(i < 0 ? this.childNodes.length : i, 0, ...kids);
    this._inserted(kids);
    return child;
  }
  removeChild(child) {
    const i = this.childNodes.indexOf(child);
    if (i >= 0) this.childNodes.splice(i, 1);
    child.parentNode = null;
    return child;
  }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  replaceWith(...nodes) {
    const p = this.parentNode;
    if (!p) return;
    for (const n of nodes) p.insertBefore(n, this);
    p.removeChild(this);
  }
  contains(n) { while (n) { if (n === this) return true; n = n.parentNode; } return false; }
  get textContent() { return this.childNodes.map((c) => c.textContent).join(""); }
  set textContent(v) {
    for (const c of this.childNodes) c.parentNode = null;
    this.childNodes = [];
    if (this.localName === "select") this._selectedIndex = null;
    const s = v === null || v === undefined ? "" : String(v);
    if (s) this.appendChild(this.ownerDocument.createTextNode(s));
  }
  _walk(fn) { for (const c of this.childNodes) { if (c instanceof FakeElement) { fn(c); c._walk(fn); } } }
  querySelectorAll(sel) {
    const sels = parseSelector(sel);
    const out = [];
    this._walk((e) => { if (sels.some((p) => matchComplex(e, p))) out.push(e); });
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); }
  dispatchEvent(ev) {
    if (!ev.target) ev.target = this;
    let n = this;
    while (n) {
      ev.currentTarget = n;
      for (const fn of (n.listeners[ev.type] || []).slice()) fn.call(n, ev);
      if (!ev.bubbles || ev._stopped) break;
      n = n.parentNode;
    }
    return !ev.defaultPrevented;
  }
}
class FakeText extends FakeNode {
  constructor(doc, text) { super(doc); this.data = String(text); }
  get nodeType() { return 3; }
  get textContent() { return this.data; }
  set textContent(v) { this.data = String(v); }
}
class FakeFragment extends FakeNode { get nodeType() { return 11; } }
class FakeElement extends FakeNode {
  constructor(doc, tag) {
    super(doc);
    this.localName = tag.toLowerCase();
    this.tagName = tag.toUpperCase();
    this.attrs = new Map();
    this.classList = new ClassList(this);
    this.style = {};
    this._value = null;
    this._checked = null;
    this._selectedIndex = null;
  }
  get nodeType() { return 1; }
  getAttribute(n) { n = n.toLowerCase(); return this.attrs.has(n) ? this.attrs.get(n) : null; }
  setAttribute(n, v) {
    n = n.toLowerCase();
    if (n.startsWith("on")) this.ownerDocument.inlineHandlers.push(n);
    if (n === "style") this.ownerDocument.inlineStyles.push(String(v));
    this.attrs.set(n, String(v));
  }
  hasAttribute(n) { return this.attrs.has(n.toLowerCase()); }
  removeAttribute(n) { this.attrs.delete(n.toLowerCase()); }
  get tabIndex() { const v = this.getAttribute("tabindex"); return v === null ? 0 : Number(v); }
  set tabIndex(v) { this.setAttribute("tabindex", String(v)); }
  get rows() {
    if (this.localName === "tbody" || this.localName === "table") return this.children.filter((c) => c.localName === "tr");
    return Number(this.getAttribute("rows") || 0);
  }
  set rows(v) { this.setAttribute("rows", String(v)); }
  get options() {
    const out = [];
    this._walk((e) => { if (e.localName === "option") out.push(e); });
    return out;
  }
  _selected() {
    const opts = this.options;
    if (this._selectedIndex === null) return opts.find((o) => o.hasAttribute("selected")) || opts[0] || null;
    return opts[this._selectedIndex] || null;
  }
  get selectedIndex() { const o = this._selected(); return o ? this.options.indexOf(o) : -1; }
  get value() {
    if (this.localName === "select") { const o = this._selected(); return o ? o.value : ""; }
    if (this.localName === "option") return this.hasAttribute("value") ? this.getAttribute("value") : this.textContent;
    if (this._value !== null) return this._value;
    return this.localName === "textarea" ? this.textContent : (this.getAttribute("value") || "");
  }
  set value(v) {
    if (this.localName === "select") { this._selectedIndex = this.options.findIndex((o) => o.value === String(v)); return; }
    if (this.localName === "option") { this.setAttribute("value", v); return; }
    this._value = String(v);
  }
  get checked() { return this._checked === null ? this.hasAttribute("checked") : this._checked; }
  set checked(v) { this._checked = Boolean(v); }
  remove(i) {
    if (this.localName === "select" && typeof i === "number") { const o = this.options[i]; if (o) o.remove(); return; }
    super.remove();
  }
  matches(sel) { return parseSelector(sel).some((p) => matchComplex(this, p)); }
  closest(sel) { let n = this; while (n instanceof FakeElement) { if (n.matches(sel)) return n; n = n.parentNode; } return null; }
  focus() { this.ownerDocument.activeElement = this; }
  blur() {}
  select() {}
  scrollIntoView() {}
  click() { this.dispatchEvent(makeEvent("click")); }
  showModal() { this.setAttribute("open", ""); }
  close() { if (!this.hasAttribute("open")) return; this.removeAttribute("open"); this.dispatchEvent(makeEvent("close", {bubbles: false})); }
}
for (const [prop, attr] of Object.entries(STR)) {
  Object.defineProperty(FakeElement.prototype, prop, {
    get() { const v = this.getAttribute(attr); return v === null ? "" : v; },
    set(v) { this.setAttribute(attr, String(v)); },
  });
}
for (const [prop, attr] of Object.entries(BOOL)) {
  Object.defineProperty(FakeElement.prototype, prop, {
    get() { return this.hasAttribute(attr); },
    set(v) { if (v) this.setAttribute(attr, ""); else this.removeAttribute(attr); },
  });
}
class FakeDocument extends FakeNode {
  constructor() {
    super(null);
    this.ownerDocument = this;
    this.activeElement = null;
    this.title = "";
    this.readyState = "complete";
    this.created = [];
    this.scripts = [];
    this.inlineHandlers = [];
    this.inlineStyles = [];
  }
  createElement(tag) { const e = new FakeElement(this, tag); this.created.push(e.localName); return e; }
  createTextNode(t) { return new FakeText(this, t); }
  createDocumentFragment() { return new FakeFragment(this); }
  get documentElement() { return this.children[0] || null; }
  get head() { return this.querySelector("head"); }
  get body() { return this.querySelector("body"); }
  getElementById(id) { return this.querySelector("#" + id); }
  _onInsert(node) {
    if (node instanceof FakeElement && node.localName === "script" && node.isConnected) this.scripts.push(node.getAttribute("src"));
  }
}
function makeEvent(type, extra) {
  return Object.assign({type, bubbles: true, defaultPrevented: false, target: null,
    preventDefault() { this.defaultPrevented = true; }, stopPropagation() { this._stopped = true; }},
    extra || {});
}
function buildDocument(tree) {
  const doc = new FakeDocument();
  const build = (parent, node) => {
    if (typeof node === "string") { parent.appendChild(doc.createTextNode(node)); return; }
    const e = new FakeElement(doc, node[0]);
    for (const [k, v] of Object.entries(node[1])) e.attrs.set(k, v);
    parent.appendChild(e);
    for (const c of node[2]) build(e, c);
  };
  build(doc, tree);
  doc.scripts = [];                 // only scripts added after the page loaded
  doc.created = [];
  doc.activeElement = doc.body;
  return doc;
}
function allElements(root) { const out = []; root._walk((e) => out.push(e)); return out; }
function setup(tree, opts) {
  const doc = buildDocument(tree);
  const store = new Map(Object.entries(opts.storage || {}));
  const calls = [];
  const win = {
    location: {search: "", pathname: "/", hash: opts.hash || "", protocol: "http:",
               href: "http://127.0.0.1:8766/", reload() {}},
    history: {replaceState() {}, pushState(s, t, url) { win.location.hash = url; }},
    matchMedia: () => ({matches: false}),
    listeners: {},
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
  };
  if (opts.tracker !== undefined) win.TRACKER = opts.tracker;
  globalThis.window = win;
  globalThis.document = doc;
  globalThis.localStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
  globalThis.fetch = async (url, init) => {
    const call = {url: String(url), method: (init && init.method) || "GET",
                  headers: Object.assign({}, (init && init.headers) || {}),
                  body: init ? init.body : undefined};
    calls.push(call);
    const res = await opts.respond(call);
    const status = res.status || 200;
    return {ok: status >= 200 && status < 300, status,
            json: async () => { if (res.text !== undefined) throw new SyntaxError("not JSON"); return JSON.parse(JSON.stringify(res.body)); },
            blob: async () => new Blob([res.bytes || ""])};
  };
  return {doc, win, calls, store};
}
const settle = (ms) => new Promise((r) => setTimeout(r, ms || 20));
module.exports = {setup, makeEvent, allElements, settle};
"""


def _run_node(tmp_path: Path, script: str, *args: str, timeout: int = 120) -> str:
    (tmp_path / "fakedom.js").write_text(FAKE_DOM, encoding="utf-8")
    (tmp_path / "tree.json").write_text(json.dumps(_page_tree()), encoding="utf-8")
    path = tmp_path / "run.js"
    path.write_text(script, encoding="utf-8")
    r = subprocess.run([NODE, str(path), str(SITE / "app.js"), str(SITE / "tracker.js"),
                        str(tmp_path / "tree.json"), *args],
                       capture_output=True, text=True, encoding="utf-8", timeout=timeout,
                       cwd=str(tmp_path))
    assert r.returncode == 0, (r.stdout + "\n" + r.stderr)[-6000:]
    return r.stdout


JOBS_JS = r"""
const job = (o) => Object.assign({category: "chipmakers", url: "https://example.com/x",
  location: "", state: "", location_uncertain: false, type: "Full-time", tags: ["A"],
  posted: "2026-12-10", posted_label: "", first_seen: "2026-12-01", is_new: false}, o);
const JOBS = {generated_at: "2026-12-22T11:00:00Z", jobs: [
  job({id: "Micron:1", company: "Micron", title: "Etch Engineer", posted: "2026-12-20"}),
  job({id: "KLA:2", company: "KLA", title: "Metrology Intern", type: "Intern"}),
  job({id: "Cerebras:3", company: "Cerebras", title: "Thermal Engineer", type: "Other", tags: ["B"],
       url: "https://example.com/c3"}),
  job({id: "Micron:5", company: "Micron", title: "Etch Engineer II"}),
]};
const STATUS = {generated_at: "2026-12-22T11:00:00Z", companies: []};
"""


# ---------------------------------------------------------------- Node: pure helpers

PURE_TEST = r"""
const assert = require("assert");
const {setup, allElements} = require("./fakedom.js");
const S = require(process.argv[2]);
const T = require(process.argv[3]);
const tree = JSON.parse(require("fs").readFileSync(process.argv[4], "utf8"));
const {doc} = setup(tree, {respond: () => ({status: 404, body: {}})});

// ---------------- Markdown: safety
const render = (md, terms) => {
  const box = doc.createElement("div");
  box.appendChild(T.renderMarkdown(md, terms || [], doc));
  return box;
};
const ALLOWED = new Set(["p", "h3", "h4", "h5", "h6", "ul", "ol", "li", "strong", "em", "code", "pre",
                         "a", "br", "hr", "blockquote", "div", "table", "thead", "tbody", "tr", "th",
                         "td", "mark"]);
function checkSafe(box) {
  for (const e of allElements(box)) {
    assert.ok(ALLOWED.has(e.localName), "unexpected element " + e.localName);
    for (const name of e.attrs.keys()) {
      assert.ok(["href", "target", "rel", "class", "start"].includes(name), "attribute " + name);
    }
    if (e.localName === "a") {
      assert.match(e.getAttribute("href"), /^(https?:\/\/[^\s]+|mailto:[^\s]+)$/i);
      assert.strictEqual(e.getAttribute("rel"), "noopener noreferrer");
      assert.strictEqual(e.getAttribute("target"), "_blank");
    }
  }
}
const links = (box) => allElements(box).filter((e) => e.localName === "a").map((e) => e.getAttribute("href"));

const evil = [
  "[click](javascript:alert(1))", "[x](JaVaScRiPt:alert(1))", "[x]( javascript:alert(1) )",
  "[x](<javascript:alert(1)>)", "[x](data:text/html;base64,PHNjcmlwdD4=)", "[x](vbscript:msgbox(1))",
  "[x](&#106;avascript:alert(1))", "[x](java\\script:alert(1))", "[x](//evil.example/a)",
  "[x](/relative/path)", "[x](file:///etc/passwd)", "[x](https://)", "[x](\"https://a.example\")",
  "[x](https://a.example/\"onmouseover=\"alert(1))",
];
for (const md of evil) {
  const box = render(md);
  checkSafe(box);
  assert.deepStrictEqual(links(box), [], md);
}
let box = render("<script>alert(1)</script> <img src=x onerror=alert(1)> <iframe src=//x></iframe>");
checkSafe(box);
assert.ok(box.textContent.includes("<script>alert(1)</script>"));
assert.ok(box.textContent.includes("<img src=x onerror=alert(1)>"));
box = render("![logo](https://evil.example/x.png) ![a](javascript:alert(1)) text");
checkSafe(box);
assert.ok(!allElements(box).some((e) => e.localName === "img"));
assert.strictEqual(box.textContent.trim(), "logo a text");
box = render("[ok](https://example.com/jobs?id=1&x=2) and [mail](mailto:hr@example.com) and "
  + "[nested [inner](https://b.example)](https://a.example)");
checkSafe(box);
assert.deepStrictEqual(links(box), ["https://example.com/jobs?id=1&x=2", "mailto:hr@example.com",
                                    "https://a.example"]);
// backslash escapes (scraper/jd.py) are literal characters, never markup
box = render("\\<b\\> \\[not a link\\](https://x.example) \\*not em\\* snake\\_case \\\\ \\&amp;");
checkSafe(box);
assert.deepStrictEqual(links(box), []);
assert.strictEqual(box.textContent, "<b> [not a link](https://x.example) *not em* snake_case \\ &amp;");
assert.ok(!allElements(box).some((e) => e.localName === "em" || e.localName === "strong"));
// code keeps "<" as text
box = render("Use `<b>` here\n\n````\n<script>alert(1)</script>\n```\n````");
checkSafe(box);
assert.strictEqual(box.querySelector("code").textContent, "<b>");
assert.strictEqual(box.querySelector("pre code").textContent, "<script>alert(1)</script>\n```");

// ---------------- Markdown: structure
box = render("# Top\n\n## About **us**\n\nWe are **great** & *fast* and _neat_, snake_case_word.\n"
  + "Line two\n\n- One\n- Two\n  - Nested **bold**\n\n1. First\n2. Second\n\n3) x\n\n> Quote *it*\n\n---\n\n"
  + "| A | B |\n| --- | --- |\n| 1 | 2 |\n\nSetext\n===");
checkSafe(box);
const tags = allElements(box).map((e) => e.localName);
assert.strictEqual(box.querySelector("h3").textContent, "Top");
assert.strictEqual(box.querySelector("h4").textContent, "About us");
assert.strictEqual(box.querySelector("h4 strong").textContent, "us");
const p = box.querySelector("p");
assert.deepStrictEqual(p.querySelectorAll("strong").map((e) => e.textContent), ["great"]);
assert.deepStrictEqual(p.querySelectorAll("em").map((e) => e.textContent), ["fast", "neat"]);
assert.ok(p.textContent.includes("snake_case_word"));
assert.strictEqual(p.querySelectorAll("br").length, 1);            // line breaks are kept
assert.strictEqual(box.querySelectorAll("ul").length, 2);          // outer + nested
assert.strictEqual(box.querySelector("ul").children.length, 2);
assert.strictEqual(box.querySelector("ul ul li strong").textContent, "bold");
assert.strictEqual(box.querySelectorAll("ol").length, 2);
assert.strictEqual(box.querySelectorAll("ol")[1].getAttribute("start"), "3");
assert.strictEqual(box.querySelector("blockquote em").textContent, "it");
assert.ok(tags.includes("hr") && tags.includes("table"));
assert.deepStrictEqual(box.querySelectorAll("th").map((e) => e.textContent), ["A", "B"]);
assert.strictEqual(box.querySelectorAll("h3")[1].textContent, "Setext");

// real scraper/jd.py output (html_to_markdown of a sample posting)
const JDMD = process.env.JD_MD || "";
if (JDMD) {
  box = render(JDMD);
  checkSafe(box);
  assert.deepStrictEqual(links(box), ["mailto:a@b.com"]);
  assert.ok(box.textContent.includes("<tag>") && box.textContent.includes("snake_case"));
  assert.ok(!box.textContent.includes("\\"), "escapes must not show");
  assert.strictEqual(box.querySelector("h4").textContent, "About us");
  assert.ok(box.textContent.includes('print("```")'));           // code with "<" comes as escaped text
  assert.ok(box.textContent.includes("2*3 <tag> [x] `code` &amp;"));
  assert.deepStrictEqual(box.querySelectorAll("th").map((e) => e.textContent), ["A", "B"]);
  assert.strictEqual(box.querySelector("ul ul strong").textContent, "bold");
}

// hostile sizes and nesting finish quickly
const t0 = Date.now();
for (const md of ["[".repeat(60000) + "]", "*".repeat(100000) + "a", "`".repeat(50001) + "x",
                  "> ".repeat(3000) + "deep", "- ".repeat(2000) + "x", "_a ".repeat(40000),
                  ("[a](" + "(".repeat(5000)) + "\n", "x\n".repeat(200000),
                  "**a ".repeat(30000), "<".repeat(200000)]) {
  checkSafe(render(md));
}
assert.ok(Date.now() - t0 < 8000, "renderer too slow: " + (Date.now() - t0) + " ms");
const ast = JSON.stringify(T.parseMarkdown("![x](https://e.example/i.png) [y](javascript:z)"));
assert.ok(!ast.includes("image") && !ast.includes("javascript"));

// ---------------- highlighting
assert.deepStrictEqual(T.searchTerms("Thermal  CFD, thermal-sim ß"), ["thermal", "cfd", "sim", "ß"]);
assert.deepStrictEqual(T.highlightSegments("Thermal engineer; thermo, isothermal", ["therm"]), [
  {text: "Therm", match: true}, {text: "al engineer; ", match: false},
  {text: "therm", match: true}, {text: "o, isothermal", match: false}]);
assert.deepStrictEqual(T.highlightSegments("a.b axb", ["a.b"]), [{text: "a.b", match: true},
  {text: " axb", match: false}]);
assert.deepStrictEqual(T.highlightSegments("Ätzen ätzer", ["ätz"]).filter((s) => s.match).length, 2);
assert.deepStrictEqual(T.highlightSegments("", ["x"]), []);
assert.deepStrictEqual(T.highlightSegments("plain", []), [{text: "plain", match: false}]);
box = doc.createElement("div");
T.appendHighlighted(box, "<b>therm</b> x", ["therm"], doc);
assert.deepStrictEqual(box.children.map((e) => e.localName), ["mark"]);
assert.strictEqual(box.textContent, "<b>therm</b> x");
box = render("Thermal **thermo** `therm`", ["therm"]);
assert.strictEqual(box.querySelectorAll("mark").length, 3);
box = doc.createElement("p");
T.appendParts(box, [{text: "an ", match: false}, {text: "<i>etch</i>", match: true}, null, "x"], doc);
assert.deepStrictEqual(box.children.map((e) => e.localName), ["mark"]);
assert.strictEqual(box.textContent, "an <i>etch</i>");

// ---------------- applications: sort, filter, counts
const A = (o) => Object.assign({status: "Applied", job_snapshot: {}, created_at: "2026-12-01T09:00:00"}, o);
const apps = [
  A({id: "a", date_applied: "2026-12-20", job_snapshot: {company: "Micron", title: "Etch"},
     follow_up: "2026-12-30", cv: {name: "CV v3"}}),
  A({id: "b", status: "Saved", date_applied: null, created_at: "2026-12-21T10:00:00",
     job_snapshot: {company: "amd", title: "Packaging"}}),
  A({id: "c", status: "Interview", date_applied: "2026-12-02", job_snapshot: {company: "KLA", title: "Zeta"},
     follow_up: "2026-12-10", cv: {original_name: "a.pdf"}}),
  A({id: "d", status: "Rejected", date_applied: "2026-12-15", job_snapshot: {company: "Intel", title: "Alpha"}}),
];
const ids = (l) => l.map((a) => a.id);
assert.deepStrictEqual(ids(T.sortApps(apps, "date", "desc")), ["a", "d", "c", "b"]);   // newest first, unapplied last
assert.deepStrictEqual(ids(T.sortApps(apps, "date", "asc")), ["c", "d", "a", "b"]);
assert.deepStrictEqual(ids(T.sortApps(apps, "company", "asc")), ["b", "d", "c", "a"]);
assert.deepStrictEqual(ids(T.sortApps(apps, "title", "desc")), ["c", "b", "a", "d"]);
assert.deepStrictEqual(ids(T.sortApps(apps, "status", "asc", T.DEFAULT_STATUSES)), ["b", "a", "c", "d"]);
assert.deepStrictEqual(ids(T.sortApps(apps, "follow_up", "asc")), ["c", "a", "b", "d"]);
assert.deepStrictEqual(ids(T.sortApps(apps, "cv", "asc")), ["c", "a", "b", "d"]);
assert.deepStrictEqual(ids(T.sortApps(apps, "bogus")), ids(T.sortApps(apps, "date", "desc")));
assert.deepStrictEqual(ids(T.filterApps(apps, {status: "Saved"})), ["b"]);
assert.deepStrictEqual(ids(T.filterApps(apps, {from: "2026-12-15"})), ["a", "b", "d"]);    // saved date counts
assert.deepStrictEqual(ids(T.filterApps(apps, {from: "2026-12-03", to: "2026-12-20"})), ["a", "d"]);
assert.deepStrictEqual(ids(T.filterApps(apps, {to: "nonsense"})), ids(apps));
assert.deepStrictEqual(T.statusCounts(apps.concat([A({id: "e", status: "Custom"})]), T.DEFAULT_STATUSES),
  [{status: "Saved", count: 1}, {status: "Applied", count: 1}, {status: "Interview", count: 1},
   {status: "Rejected", count: 1}, {status: "Custom", count: 1}]);
const groups = T.attentionGroups([{kind: "stale", id: "1"}, {kind: "interview_soon", id: "2"},
  {kind: "weird", id: "3"}, {kind: "stale", id: "4"}, null, {kind: "stale"}]);
assert.deepStrictEqual(groups.map((g) => [g.kind, g.items.length]),
  [["interview_soon", 1], ["stale", 2], ["other", 1]]);
assert.strictEqual(T.isApplied({status: "Saved", date_applied: "2026-12-01"}), false);
assert.strictEqual(T.isApplied({status: "Applied"}), true);
assert.strictEqual(T.isApplied({status: "Withdrawn", date_applied: null}), false);
assert.strictEqual(T.isApplied({status: "Withdrawn", date_applied: "2026-12-01"}), true);
assert.strictEqual(T.isApplied(null), false);
const snap = T.jobSnapshot({id: "X:1", company: "X", title: "T", url: "javascript:alert(1)", tags: ["A", 3]});
assert.deepStrictEqual(snap, {id: "X:1", company: "X", title: "T", location: null, url: "",
  posted: null, category: null, tags: ["A", "3"], type: null});

// ---------------- dates
assert.strictEqual(T.isoDate(new Date(2026, 11, 22, 23, 59)), "2026-12-22");
assert.strictEqual(T.isoDate(new Date(2027, 0, 1, 0, 1)), "2027-01-01");
assert.strictEqual(T.addDays("2026-12-28", 7), "2027-01-04");
assert.strictEqual(T.addDays("2026-02-30", 1), null);
assert.ok(T.realDay("2028-02-29") && !T.realDay("2026-02-29") && !T.realDay("2026-1-1"));
assert.strictEqual(T.interviewValue("2026-12-30T14:30"), "2026-12-30T14:30");
assert.strictEqual(T.interviewValue("2026-12-30T14:30:59"), "2026-12-30T14:30");
for (const bad of ["2026-12-30T25:00", "2026-12-30", "2026-02-30T10:00", "x", null]) {
  assert.strictEqual(T.interviewValue(bad), "", String(bad));
}
assert.ok(!T.fmtDay("2026-12-22", "2026-12-01").includes("2026"));
assert.ok(T.fmtDay("2025-12-22", "2026-01-01").includes("2025"));
assert.ok(T.fmtDateTime("2026-12-22T14:05:00").includes("2026"));
assert.strictEqual(T.fmtDateTime("junk"), "junk");

// ---------------- files and errors
assert.strictEqual(T.checkFile("CV v3.PDF", 1000), null);
assert.strictEqual(T.checkFile("cv.pdf", 20 * 1024 * 1024), null);
assert.match(T.checkFile("cv.pdf", 20 * 1024 * 1024 + 1), /20 MB/);
assert.match(T.checkFile("cv.pdf", 0), /empty/);
assert.match(T.checkFile("setup.exe", 10), /\.exe files are not accepted/);
assert.match(T.checkFile("README", 10), /without an extension/);
for (const ext of [".pdf", ".docx", ".doc", ".rtf", ".odt", ".txt", ".md"]) {
  assert.strictEqual(T.checkFile("a" + ext, 1), null, ext);
}
assert.strictEqual(T.guessKind("x.pdf", false), "cv");
assert.strictEqual(T.guessKind("Cover letter KLA.docx", true), "cover_letter");
assert.strictEqual(T.guessKind("transcript.pdf", true), "other");
assert.strictEqual(T.fmtSize(1536), "2 KB");
assert.strictEqual(T.fmtSize(1.5 * 1024 * 1024), "1.5 MB");
const F = T.friendlyError;
assert.match(F(0, null), /Can't reach the tracker/);
assert.strictEqual(F(500, null), "Something went wrong on the tracker (HTTP 500).");
assert.strictEqual(F(500, {error: "Something went wrong in the tracker. Details are in the tracker's terminal window.",
                          code: "internal"}),
                   "Something went wrong in the tracker. Details are in the tracker's terminal window.");
assert.strictEqual(F(500, {code: "internal"}), "Something went wrong on the tracker (HTTP 500).");
assert.strictEqual(F(500, "Internal Server Error"), "Something went wrong on the tracker (HTTP 500).");
assert.match(F(502, {error: "could not open it"}), /HTTP 502\): could not open it/);
assert.match(F(403, {code: "bad_token"}), /Reload the page/);
assert.match(F(403, {code: "bad_host"}), /address/);
assert.match(F(403, {code: "bad_origin"}), /address/);
assert.match(F(409, {code: "duplicate", app_id: "x"}), /already tracked/);
assert.match(F(409, {code: "setup_required"}), /data folder/);
assert.match(F(409, {code: "file_in_use"}), /Close it and try again/);
assert.match(F(413, {error: "request is too large"}), /20 MB/);
assert.match(F(415, {error: "file contents do not look like a .pdf file"}), /do not look like a \.pdf/);
assert.match(F(400, {error: "unknown status 'x'"}), /^Not saved: unknown status/);
assert.match(F(404, {error: "nope", code: "not_found"}), /may have been deleted/);
assert.match(F(418, null), /HTTP 418/);

// ---------------- routes
const known = ["jobs", "applications", "app"];
assert.deepStrictEqual(T.routeOf("", known), {view: "jobs", id: null});
assert.deepStrictEqual(T.routeOf("#tracker/applications", known), {view: "applications", id: null});
assert.deepStrictEqual(T.routeOf("#tracker/application/abc%20d", known), {view: "app", id: "abc d"});
assert.deepStrictEqual(T.routeOf("#tracker/bogus", known), {view: "jobs", id: null});
assert.deepStrictEqual(T.routeOf("#tracker/app", known), {view: "jobs", id: null});
assert.deepStrictEqual(T.routeOf("#tracker/%E0%A4%A", known), {view: "jobs", id: null});
assert.strictEqual(T.routeOf("#sources", known), null);

// tracker.js is inert without window.TRACKER (and app.js says it is not tracker mode)
assert.strictEqual(T.boot({trackerConfig: () => null, isTrackerMode: () => false}), false);

// ---------------- app.js: tracker config, marks export, tracker filters
assert.strictEqual(S.trackerConfig(undefined), null);
assert.strictEqual(S.trackerConfig({}), null);
assert.strictEqual(S.trackerConfig({TRACKER: {token: "short"}}), null);
assert.strictEqual(S.trackerConfig({TRACKER: {token: 12345678901234567890}}), null);
const tok = "t".repeat(40);
assert.deepStrictEqual(Object.assign({}, S.trackerConfig({TRACKER: {token: tok, apiBase: "/api"}})),
                       {token: tok, apiBase: "/api"});
assert.deepStrictEqual(Object.assign({}, S.trackerConfig({TRACKER: {token: tok}})), {token: tok, apiBase: "/api"});
for (const base of ["//evil.example/api", "https://evil.example/api", "api", "/api?x", 5]) {
  assert.strictEqual(S.trackerConfig({TRACKER: {token: tok, apiBase: base}}), null, String(base));
}
assert.strictEqual(S.trackerConfig({get TRACKER() { throw new Error("x"); }}), null);
assert.strictEqual(S.trackerConfig({TRACKER: "string"}), null);

const jobs = S.prepareJobs([
  {id: "A:1", company: "A", title: "One", type: "Full-time", tags: [], posted: "2026-12-20"},
  {id: "B:2", company: "B", title: "Two", type: "Full-time", tags: [], posted: "2026-12-19"},
  {id: "C:3", company: "C", title: "Three", type: "Full-time", tags: [], posted: "2026-12-18"},
  {id: "D:4", company: "D", title: "Four", type: "Full-time", tags: [], posted: "2026-12-17"},
], S.dayNumber("2026-12-22"));
const st = {"A:1": "Saved", "B:2": "Applied", "C:3": "Withdrawn"};
const track = {status: (id) => st[id] || null, applied: (id) => id === "B:2"};
const today = S.dayNumber("2026-12-22");
const run = (f, ctx) => S.filterJobs(S.sortJobs(jobs, "posted"),
  S.cleanFilters(Object.assign({tab: "all"}, f)), Object.assign({today}, ctx)).list.map((j) => j.id);
const tctx = {trackerMode: true, track, marks: {saved: {"D:4": "x"}, applied: {"A:1": "x"}}};
assert.deepStrictEqual(run({tTrackedOnly: true}, tctx), ["A:1", "B:2", "C:3"]);
assert.deepStrictEqual(run({tHideApplied: true}, tctx), ["A:1", "C:3", "D:4"]);
assert.deepStrictEqual(run({tStatus: "none"}, tctx), ["D:4"]);
assert.deepStrictEqual(run({tStatus: "Saved"}, tctx), ["A:1"]);
assert.deepStrictEqual(run({tStatus: "Saved", tTrackedOnly: true, tHideApplied: true}, tctx), ["A:1"]);
// in tracker mode the public marks filters are ignored, even if remembered
assert.deepStrictEqual(run({saved: true, hideApplied: true}, tctx), ["A:1", "B:2", "C:3", "D:4"]);
// tracker mode before tracker.js loaded: no tracker filtering, no marks filtering
assert.deepStrictEqual(run({tTrackedOnly: true, saved: true}, {trackerMode: true}),
                       ["A:1", "B:2", "C:3", "D:4"]);
// public site: tracker filters do nothing, marks work as before
const pctx = {marks: {saved: {"D:4": "x"}, applied: {"A:1": "x"}}};
assert.deepStrictEqual(run({tTrackedOnly: true, tStatus: "Saved"}, pctx), ["A:1", "B:2", "C:3", "D:4"]);
assert.deepStrictEqual(run({saved: true}, pctx), ["D:4"]);
assert.deepStrictEqual(run({hideApplied: true}, pctx), ["B:2", "C:3", "D:4"]);
const f = S.cleanFilters({tStatus: "Interview", tHideApplied: true, tTrackedOnly: true, saved: true});
assert.strictEqual(S.activeFilterCount(f, true), 3);
assert.strictEqual(S.activeFilterCount(f, false), 1);
assert.strictEqual(S.activeFilterCount(f), 1);
assert.strictEqual(S.cleanFilters({tStatus: "x".repeat(61)}).tStatus, "");
assert.strictEqual(S.cleanFilters({tStatus: "a\u0001"}).tStatus, "");
assert.strictEqual(S.cleanFilters({tStatus: 5}).tStatus, "");
assert.ok(!S.filtersToParams(f).toString().includes("Interview"));   // personal: never in links

const exp = S.marksExport({
  saved: {"Micron:JR1": "2026-12-20", "KLA:R5": "yes", "Bad:date": "2026-02-30", "": "2026-01-01",
          ["L:" + "x".repeat(400)]: "2026-01-01"},
  applied: {"Micron:JR1": "2026-12-21", "Etched:9": "2026-12-19", "Gone:1": ""},
}, new Date(Date.UTC(2026, 11, 22, 10, 0, 0, 123)));
assert.deepStrictEqual(exp, {version: 1, exported_at: "2026-12-22T10:00:00Z", marks: {
  "Bad:date": {saved: true, applied: false},
  "Etched:9": {saved: false, applied: "2026-12-19"},
  "KLA:R5": {saved: true, applied: false},
  "Micron:JR1": {saved: "2026-12-20", applied: "2026-12-21"},
}});
assert.deepStrictEqual(S.marksExport(null, new Date(0)).marks, {});
console.log(JSON.stringify(exp));
"""


@pytest.fixture(scope="module")
def jd_markdown():
    from scraper import jd
    html = ("<h2>About <b>us</b></h2><p>We are <strong>great</strong> &amp; <em>fast</em>."
            " Use snake_case and 2*3 &lt;tag&gt; [x] `code` &amp;amp;</p><p>Line one<br>Line two</p>"
            "<ul><li>One <a href=\"javascript:alert(1)\">bad</a></li><li>Two<ul><li>Nested <b>bold</b>"
            "</li></ul></li></ul><table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr>"
            "</table><pre>if a &lt; b:\n  print(\"```\")</pre><img src=x alt=\"alt*text\">"
            " <a href=\"mailto:a@b.com\">mail</a><script>alert(1)</script>")
    return jd.html_to_markdown(html)


@needs_node
def test_tracker_and_app_pure_helpers(tmp_path, monkeypatch, jd_markdown):
    monkeypatch.setenv("JD_MD", jd_markdown)
    out = _run_node(tmp_path, PURE_TEST).strip().splitlines()
    exported = json.loads(out[-1])

    # The export is exactly what the tracker's "Import marks" reads.
    from apptracker import attention
    marks = attention.parse_marks(json.dumps(exported))
    assert marks == {"Bad:date": {"status": "Saved", "date": None},
                     "Etched:9": {"status": "Applied", "date": "2026-12-19"},
                     "KLA:R5": {"status": "Saved", "date": None},
                     "Micron:JR1": {"status": "Applied", "date": "2026-12-21"}}
    jobs = {"Micron:JR1": {"id": "Micron:JR1", "company": "Micron", "title": "Etch"},
            "KLA:R5": {"id": "KLA:R5", "company": "KLA", "title": "Intern"}}
    closed = {"Etched:9": {"id": "Etched:9", "company": "Etched", "title": "Thermal"}}
    existing = [{"id": "r1", "job_id": "KLA:R5", "status": "Saved"}]
    plan = attention.plan_marks_import(exported, existing, jobs, closed)
    assert [(c["job_id"], c["status"], c["date"]) for c in plan["create"]] == [
        ("Etched:9", "Applied", "2026-12-19"), ("Micron:JR1", "Applied", "2026-12-21")]
    assert [s["job_id"] for s in plan["skip"]] == ["KLA:R5"]
    assert plan["unknown"] == ["Bad:date"]


# ---------------------------------------------------------------- Node: the public site (no TRACKER)

PUBLIC_TEST = JOBS_JS + r"""
const assert = require("assert");
const {setup, makeEvent, allElements, settle} = require("./fakedom.js");
const tree = JSON.parse(require("fs").readFileSync(process.argv[4], "utf8"));
(async () => {
  const env = setup(tree, {
    storage: {"semi-jobs:filters:v1": JSON.stringify({tab: "all"}),
              "semi-jobs:marks:v1": JSON.stringify({saved: {"KLA:2": "2026-12-20"}, applied: {}})},
    respond: (c) => c.url === "data/jobs.json" ? {body: JOBS}
      : c.url === "data/status.json" ? {body: STATUS} : {status: 404, body: {}},
  });
  const {doc, calls} = env;
  const before = doc.created.length;
  const S = require(process.argv[2]);
  S.init();
  await settle(50);
  // only the two data files, nothing else; no script added
  assert.deepStrictEqual(calls.map((c) => c.url).sort(), ["data/jobs.json", "data/status.json"]);
  assert.ok(calls.every((c) => !("X-Tracker-Token" in c.headers)));
  assert.deepStrictEqual(doc.scripts, []);
  const made = doc.created.slice(before);
  for (const tag of ["script", "dialog", "nav", "iframe", "textarea"]) {
    assert.ok(!made.includes(tag), "created a <" + tag + ">");
  }
  // tracker.js, even if it were loaded, does nothing without window.TRACKER
  const T = require(process.argv[3]);
  assert.strictEqual(T.boot(S), false);
  await settle(20);
  assert.strictEqual(calls.length, 2);
  // no tracker UI
  assert.ok(!doc.body.classList.contains("tracker-mode"));
  for (const e of allElements(doc)) {
    assert.ok(!(e.getAttribute("class") || "").split(/\s+/).some((c) => c.startsWith("tr-")), e.localName);
    assert.ok(!(e.getAttribute("id") || "").startsWith("tr-"), e.getAttribute("id"));
  }
  assert.strictEqual(doc.querySelectorAll("select.tr-status").length, 0);
  // the public site as before: marks buttons, marks filters, the marks column label
  const rows = doc.querySelectorAll("#jobs-body tr");
  assert.strictEqual(rows.length, 4);
  for (const tr of rows) assert.strictEqual(tr.querySelectorAll("button[data-mark]").length, 2);
  assert.ok(!doc.getElementById("f-marks").hidden && !doc.getElementById("marks-note").hidden);
  assert.strictEqual(doc.querySelector("th.c-marks").textContent, "Saved and applied marks");
  const kla = rows.find((r) => r.getAttribute("data-id") === "KLA:2");
  assert.ok(kla.classList.contains("is-saved"));
  // a mark click still works and still makes no request
  const applyBtn = rows[0].querySelector('button[data-mark="applied"]');
  applyBtn.click();
  assert.strictEqual(applyBtn.getAttribute("aria-pressed"), "true");
  assert.ok(JSON.parse(env.store.get("semi-jobs:marks:v1")).applied[rows[0].getAttribute("data-id")]);
  // Export my marks: a Blob download, no request
  let blob = null;
  const origCreate = URL.createObjectURL;
  URL.createObjectURL = (b) => { blob = b; return "blob:fake"; };
  doc.getElementById("export-marks").click();
  URL.createObjectURL = origCreate;
  assert.strictEqual(calls.length, 2);
  assert.ok(blob, "no file was made");
  const data = JSON.parse(await blob.text());
  assert.strictEqual(data.version, 1);
  assert.deepStrictEqual(Object.keys(data.marks).sort(), ["KLA:2", rows[0].getAttribute("data-id")].sort());
  assert.match(doc.getElementById("export-marks-status").textContent, /2 marks/);
  console.log("OK");
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_node
def test_public_site_without_tracker_makes_no_api_request_and_shows_no_tracker_ui(tmp_path):
    assert _run_node(tmp_path, PUBLIC_TEST).strip().endswith("OK")


# ---------------------------------------------------------------- Node: tracker mode

TRACKER_TEST = JOBS_JS + r"""
const assert = require("assert");
const {setup, makeEvent, allElements, settle} = require("./fakedom.js");
const tree = JSON.parse(require("fs").readFileSync(process.argv[4], "utf8"));
const TOKEN = process.argv[5];
const T_ISO = (() => { const d = new Date(); const p = (n) => String(n).padStart(2, "0");
  return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()); })();

const view = (o) => Object.assign({
  id: "app-1", job_id: "Micron:1", source: "scraped",
  job_snapshot: {company: "Micron", title: "Etch Engineer", location: "Boise, ID",
                 url: "https://example.com/x"},
  status: "Applied", status_history: [{status: "Applied", at: "2026-12-20T09:00:00", note: ""}],
  date_applied: "2026-12-20",
  jd: {file: null, fetched_from: null, fetched_at: null, edited: false, missing: true},
  files: [], contact: "", follow_up: null, notes: "", snooze_until: null, posting_closed_on: null,
  job_links: [], created_at: "2026-12-20T09:00:00", updated_at: "2026-12-20T09:00:00",
  folder: "f", posting_closed: false, repost: [], cv: null, last_change: "2026-12-20T09:00:00"}, o);

let n = 0;
let attentionItems = [{kind: "stale", id: "app-1", job_id: "Micron:1", company: "Micron",
  title: "Etch Engineer", status: "Applied", date: "2026-11-20", message: "Applied 32 days ago with no change",
  actions: ["mark_no_response", "snooze"]}];
const PREVIEW_MD = "## Role\n\n<script>alert(1)</script> [x](javascript:alert(1)) [ok](https://example.com/a)"
  + "\n\n![img](https://evil.example/p.png)";
const DETAIL = view({jd: {file: "job_description.md", fetched_from: "workday", fetched_at: "2026-12-20T09:00:00",
                          edited: false, missing: false},
  jd_markdown: "## About\n\nEtch **process** <b>x</b>", jd_text: "About\n\nEtch process <b>x</b>",
  files: [{kind: "cv", file: "cv - a.pdf", original_name: "a.pdf", sha256: "0".repeat(64), size: 1234}],
  cv: {file: "cv - a.pdf", original_name: "a.pdf", sha256: "0".repeat(64), name: "CV v3"},
  posting_closed: true, posting_closed_on: "2026-12-21",
  repost: [{job_id: "Micron:5", company: "Micron", title: "Etch Engineer II", location: "Boise, ID",
            url: "javascript:alert(1)", posted: "2026-12-21", score: 0.9}]});

function respond(c) {
  const body = c.body && typeof c.body === "string" ? JSON.parse(c.body) : null;
  const u = c.url;
  if (u === "data/jobs.json") return {body: JOBS};
  if (u === "data/status.json") return {body: STATUS};
  if (u === "/api/setup-state") return {body: {configured: true, needs_setup: false}};
  if (u === "/api/applications" && c.method === "GET") {
    return {body: {applications: [view()], counts: {Applied: 1}, jobs_loaded: true,
                   statuses: ["Saved", "Applied", "Assessment", "Interview", "Offer", "Rejected",
                              "Withdrawn", "No response"]}};
  }
  if (u === "/api/attention") return {body: {items: attentionItems}};
  if (u === "/api/applications" && c.method === "POST") {
    n++;
    const job = body.job || {};
    return {status: 201, body: {
      application: view({id: "app-new-" + n, job_id: body.job_id, status: body.status,
        date_applied: body.status === "Saved" ? null : T_ISO,
        status_history: [{status: body.status, at: "2026-12-22T10:00:00", note: ""}],
        job_snapshot: {company: job.company, title: job.title, url: job.url || null},
        jd: {missing: !body.jd}}),
      jd: body.fetch_jd ? {ok: false, paste: true, reason: "platform not supported"}
        : body.jd ? {ok: true, source: "greenhouse"} : null}};
  }
  if (u === "/api/jd/preview") return {body: {ok: true, source: "greenhouse", markdown: PREVIEW_MD, text: "x"}};
  if (u === "/api/applications/app-1/snooze") {
    attentionItems = [];
    return {body: {application: view({snooze_until: "2026-12-29"})}};
  }
  if (u.startsWith("/api/search?")) {
    return {body: {query: "etch", mode: "fts5", results: [{id: "app-1", fields: ["title", "jd"], snippets: [
      {field: "jd", parts: [{text: "We need an ", match: false}, {text: "etch", match: true},
                            {text: " <b>expert</b>", match: false}]},
      {field: "cv_text", parts: [{text: "secret cv", match: true}]}]}]}};
  }
  if (u === "/api/applications/app-1" && c.method === "GET") return {body: DETAIL};
  if (u === "/api/applications/app-1/files/cv%20-%20a.pdf") return {bytes: "%PDF-1.4 test"};
  if (u === "/api/applications/app-1/link-job") {
    return {body: {application: Object.assign({}, DETAIL, {job_id: "Micron:5", posting_closed: false,
                                                           repost: [], posting_closed_on: null})}};
  }
  if (u === "/api/quit") return {body: {ok: true}};
  return {status: 500, text: "Internal Server Error"};
}

const byText = (root, sel, text) => root.querySelectorAll(sel).find((e) => e.textContent === text);
const rowOf = (doc, id) => doc.querySelectorAll("#jobs-body tr").find((r) => r.getAttribute("data-id") === id);
const openDialog = (doc) => doc.querySelectorAll("dialog").find((d) => d.hasAttribute("open"));

(async () => {
  const env = setup(tree, {tracker: {token: TOKEN, apiBase: "/api"},
                           storage: {"semi-jobs:filters:v1": JSON.stringify({tab: "all", saved: true})},
                           respond});
  const {doc, calls} = env;
  const S = require(process.argv[2]);
  S.init();
  assert.deepStrictEqual(doc.scripts, ["tracker.js"]);          // app.js asked for tracker.js
  assert.ok(doc.body.classList.contains("tracker-mode"));
  const T = require(process.argv[3]);                             // what the browser would load
  assert.strictEqual(T.boot(S), true);
  await settle(80);

  // every API call carries the token; nothing else is contacted
  const api = calls.filter((c) => c.url.startsWith("/api/"));
  assert.ok(api.length >= 3);
  for (const c of calls) {
    assert.ok(c.url.startsWith("/api/") || c.url.startsWith("data/"), c.url);
    if (c.url.startsWith("/api/")) assert.strictEqual(c.headers["X-Tracker-Token"], TOKEN, c.url);
  }
  // marks replaced by the status column; marks filters hidden; tracker filters and nav shown
  const rows = doc.querySelectorAll("#jobs-body tr");
  assert.strictEqual(rows.length, 4);                           // the remembered "Saved only" is ignored
  assert.strictEqual(doc.querySelectorAll("button[data-mark]").length, 0);
  for (const tr of rows) assert.strictEqual(tr.querySelectorAll("select.tr-status").length, 1);
  assert.ok(doc.getElementById("f-marks").hidden && doc.getElementById("marks-note").hidden);
  assert.strictEqual(doc.querySelector("th.c-marks").textContent, "Status");
  assert.ok(doc.getElementById("tr-filters") && doc.getElementById("tr-f-status"));
  assert.ok(byText(doc, "nav.tr-nav button", "Quit"));
  assert.deepStrictEqual(doc.inlineHandlers, []);
  assert.deepStrictEqual(doc.inlineStyles, []);
  const micron = rowOf(doc, "Micron:1");
  assert.strictEqual(micron.querySelector("select.tr-status").value, "Applied");
  assert.ok(micron.classList.contains("is-applied"));
  assert.ok(micron.querySelector(".tr-jd-missing"));
  assert.ok(byText(micron, "button", "Fetch") && byText(micron, "button", "Paste"));
  const untracked = rowOf(doc, "KLA:2").querySelector("select.tr-status");
  assert.strictEqual(untracked.value, "");
  assert.strictEqual(untracked.options[0].textContent, "—");

  // Saved on an untracked row: POST /api/applications, fetch_jd true; JD missing shown after
  untracked.value = "Saved";
  untracked.dispatchEvent(makeEvent("change"));
  await settle(50);
  let post = calls.filter((c) => c.url === "/api/applications" && c.method === "POST").pop();
  let body = JSON.parse(post.body);
  assert.strictEqual(post.headers["X-Tracker-Token"], TOKEN);
  assert.strictEqual(post.headers["Content-Type"], "application/json");
  assert.deepStrictEqual([body.job_id, body.status, body.fetch_jd], ["KLA:2", "Saved", true]);
  assert.deepStrictEqual(Object.keys(body.job).sort(),
    ["category", "company", "id", "location", "posted", "tags", "title", "type", "url"]);
  const kla = rowOf(doc, "KLA:2");
  assert.strictEqual(kla.querySelector("select.tr-status").value, "Saved");
  assert.ok(kla.querySelector(".tr-jd-missing"));
  assert.ok(doc.querySelector(".tr-toasts").textContent.includes("platform not supported"));

  // filters from the tracker
  S.updateFilters({tTrackedOnly: true});
  assert.deepStrictEqual(doc.querySelectorAll("#jobs-body tr").map((r) => r.getAttribute("data-id")).sort(),
                         ["KLA:2", "Micron:1"]);
  S.updateFilters({tTrackedOnly: false, tHideApplied: true});
  assert.ok(!rowOf(doc, "Micron:1"));
  S.updateFilters({tHideApplied: false, tStatus: "none"});
  assert.deepStrictEqual(doc.querySelectorAll("#jobs-body tr").map((r) => r.getAttribute("data-id")).sort(),
                         ["Cerebras:3", "Micron:5"]);
  assert.strictEqual(doc.getElementById("tr-f-status").value, "none");
  assert.match(doc.getElementById("filters-active").textContent, /1 active/);
  doc.getElementById("f-reset").click();
  assert.strictEqual(doc.querySelectorAll("#jobs-body tr").length, 4);
  assert.strictEqual(doc.getElementById("tr-f-status").value, "");

  // Applied on an untracked row opens the Applied panel and previews the JD
  const cer = rowOf(doc, "Cerebras:3").querySelector("select.tr-status");
  cer.value = "Applied";
  cer.dispatchEvent(makeEvent("change"));
  await settle(50);
  const dlg = openDialog(doc);
  assert.ok(dlg && dlg.classList.contains("tr-applied"));
  const prev = calls.find((c) => c.url === "/api/jd/preview");
  assert.deepStrictEqual(JSON.parse(prev.body).job_id, "Cerebras:3");
  const md = dlg.querySelector(".tr-md");
  assert.ok(md.textContent.includes("<script>alert(1)</script>"));
  assert.ok(!allElements(md).some((e) => ["script", "img", "iframe"].includes(e.localName)));
  assert.deepStrictEqual(md.querySelectorAll("a").map((a) => a.getAttribute("href")), ["https://example.com/a"]);
  assert.ok(dlg.querySelector(".tr-drop") && byText(dlg, "button", "Choose files…"));
  assert.strictEqual(dlg.querySelector('input[type="file"]').getAttribute("accept"),
                     ".pdf,.docx,.doc,.rtf,.odt,.txt,.md");
  assert.strictEqual(doc.getElementById("tr-ap-date").value, T_ISO);   // date applied defaults to today
  doc.getElementById("tr-ap-notes").value = "Referred by Jane";
  // a file that is too large or of the wrong type is refused in the page
  const big = {name: "cv.pdf", size: 21 * 1024 * 1024};
  const exe = {name: "cv.exe", size: 10};
  dlg.dispatchEvent(makeEvent("drop", {dataTransfer: {types: ["Files"], files: [big, exe]}}));
  assert.match(dlg.querySelector(".tr-error").textContent, /20 MB.*\.exe files are not accepted/s);
  assert.strictEqual(dlg.querySelectorAll(".tr-file").length, 0);
  // the whole panel lights up while a file is dragged over it
  dlg.dispatchEvent(makeEvent("dragover", {dataTransfer: {types: ["Files"]}}));
  assert.ok(dlg.classList.contains("tr-drag"));
  dlg.dispatchEvent(makeEvent("dragleave"));
  assert.ok(!dlg.classList.contains("tr-drag"));
  // Ctrl+Enter saves
  dlg.dispatchEvent(makeEvent("keydown", {key: "Enter", ctrlKey: true}));
  await settle(50);
  post = calls.filter((c) => c.url === "/api/applications" && c.method === "POST").pop();
  body = JSON.parse(post.body);
  assert.deepStrictEqual([body.job_id, body.status, body.fetch_jd], ["Cerebras:3", "Applied", false]);
  assert.deepStrictEqual(body.jd, {markdown: PREVIEW_MD});
  assert.deepStrictEqual(body.fields, {date_applied: T_ISO, follow_up: null, contact: "",
                                       notes: "Referred by Jane"});
  assert.ok(!dlg.isConnected, "the panel closes after saving");
  assert.strictEqual(rowOf(doc, "Cerebras:3").querySelector("select.tr-status").value, "Applied");

  // My applications: table, summary, Needs attention with one-click actions
  T.navigate("applications");
  await settle(30);
  assert.ok(doc.getElementById("results-panel").hidden && !doc.getElementById("tr-apps").hidden);
  assert.strictEqual(doc.querySelectorAll("#tr-apps tbody tr").length, 3);
  assert.strictEqual(doc.querySelectorAll("#tr-apps tbody tr")[2].querySelector(".tr-c-date").textContent, "—");
  assert.ok(byText(doc, ".tr-summary button", "All 3"));
  const att = doc.querySelectorAll("#tr-apps .tr-att-item");
  assert.strictEqual(att.length, 1);
  assert.ok(byText(att[0], "button", "Mark No response"));
  byText(att[0], "button", "Snooze 7 days").click();
  await settle(50);
  const snooze = calls.find((c) => c.url === "/api/applications/app-1/snooze");
  assert.deepStrictEqual(JSON.parse(snooze.body), {days: 7});
  assert.strictEqual(doc.querySelectorAll("#tr-apps .tr-att-item").length, 0);
  // sort by company
  byText(doc, "#tr-apps th button", "Company").click();
  assert.deepStrictEqual(doc.querySelectorAll("#tr-apps tbody .tr-c-company").map((td) => td.textContent),
                         ["Cerebras", "KLA", "Micron"]);
  // search through /api/search; highlights are text nodes + <mark>, no HTML; no CV-text field
  const q = doc.getElementById("tr-q");
  q.value = "etch";
  q.dispatchEvent(makeEvent("input"));
  await settle(400);
  const search = calls.find((c) => c.url.startsWith("/api/search?"));
  assert.strictEqual(search.url, "/api/search?q=etch&limit=500");
  const hitRows = doc.querySelectorAll("#tr-apps tbody tr");
  assert.strictEqual(hitRows.length, 1);
  assert.deepStrictEqual(hitRows[0].querySelectorAll("mark").map((m) => m.textContent), ["Etch", "etch"]);
  assert.ok(hitRows[0].textContent.includes(" <b>expert</b>"));
  assert.ok(!hitRows[0].textContent.includes("secret cv"));
  assert.ok(!allElements(hitRows[0]).some((e) => e.localName === "b"));

  // application detail: JD rendered safely with highlights, PDF from a Blob, repost hint
  T.navigate("app", "app-1");
  await settle(60);
  const det = doc.getElementById("tr-detail");
  assert.ok(!det.hidden);
  assert.strictEqual(det.querySelector("h2").textContent.startsWith("Etch Engineer"), true);
  assert.strictEqual(doc.getElementById("tr-detail-status").value, "Applied");
  const jd = det.querySelector(".tr-jd .tr-md");
  assert.ok(jd.textContent.includes("<b>x</b>") && !allElements(jd).some((e) => e.localName === "b"));
  assert.deepStrictEqual(jd.querySelectorAll("mark").map((m) => m.textContent), ["Etch"]);
  assert.ok(byText(det, "button", "Copy"));
  for (const b of ["Edit", "Open folder", "Open CV", "Add file", "Delete"]) assert.ok(byText(det, ".tr-actions button", b), b);
  const pdfCall = calls.find((c) => c.url === "/api/applications/app-1/files/cv%20-%20a.pdf");
  assert.strictEqual(pdfCall.headers["X-Tracker-Token"], TOKEN);
  assert.strictEqual(calls.filter((c) => c.url === pdfCall.url).length, 1, "the PDF is downloaded once");
  const frame = det.querySelector("iframe.tr-pdf");
  assert.ok(frame && frame.getAttribute("src").startsWith("blob:"), "PDF from a Blob URL");
  assert.ok(det.querySelector(".tr-timeline"));
  const hint = det.querySelector(".tr-repost");
  assert.ok(hint && hint.textContent.includes("Etch Engineer II"));
  assert.strictEqual(hint.querySelectorAll("a").length, 0);      // its javascript: URL is not a link
  byText(hint, "button", "Link to the new posting").click();
  await settle(20);
  const confirm = openDialog(doc);
  assert.ok(confirm && confirm.classList.contains("tr-confirm"));
  assert.ok(!calls.some((c) => c.url.endsWith("/link-job")), "never links without the click");
  byText(confirm, "button", "Link to the new posting").click();
  await settle(50);
  const link = calls.find((c) => c.url === "/api/applications/app-1/link-job");
  assert.deepStrictEqual(JSON.parse(link.body), {job_id: "Micron:5"});
  assert.ok(!doc.getElementById("tr-detail").querySelector(".tr-repost"));

  // an unexpected text/plain 500 becomes a readable message
  T.navigate("app", "app-unknown");
  await settle(50);
  assert.match(doc.getElementById("tr-detail").textContent, /Something went wrong on the tracker \(HTTP 500\)/);

  // Quit: confirm, POST /api/quit, then the stopped message
  byText(doc, "nav.tr-nav button", "Quit").click();
  await settle(20);
  byText(openDialog(doc), "button", "Stop the tracker").click();
  await settle(50);
  const quit = calls.find((c) => c.url === "/api/quit");
  assert.strictEqual(quit.method, "POST");
  assert.strictEqual(quit.headers["X-Tracker-Token"], TOKEN);
  assert.ok(doc.body.textContent.includes("Tracker stopped, you can close this tab"));
  for (const c of calls) {
    if (c.url.startsWith("/api/")) assert.strictEqual(c.headers["X-Tracker-Token"], TOKEN, c.url);
  }
  assert.deepStrictEqual(doc.inlineHandlers, []);
  assert.deepStrictEqual(doc.inlineStyles, []);
  console.log("OK");
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_node
def test_tracker_mode_flows_send_the_token_and_use_the_documented_api(tmp_path):
    assert _run_node(tmp_path, TRACKER_TEST, TOKEN).strip().endswith("OK")
