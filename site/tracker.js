/* semi-jobs tracker mode (TRACKER_SPEC 4, 5.1-5.4). Vanilla JS, no build step.
 *
 * app.js loads this file only when the local tracker server injected
 * window.TRACKER = {token, apiBase}; GitHub Pages never requests it, and
 * without window.TRACKER boot() does nothing.
 *
 * - Every /api call goes through api(), which sends X-Tracker-Token (GETs too).
 *   Files are fetched the same way and shown from Blob URLs.
 * - Everything goes into the DOM with createElement / textContent; innerHTML
 *   is never used. The saved JD is Markdown (scraper/jd.py escapes) and is
 *   rendered by parseMarkdown() + renderMarkdown() only: raw HTML stays text,
 *   images are never shown, links only for http(s) and mailto. The page does
 *   not rely on the server's Markdown checks.
 * - No inline event handlers or style attributes (the local page's CSP).
 * - Search uses the default fields only (no CV text; that is a later feature).
 *
 * Views: Jobs (app.js's tables, plus a status column and filters), My
 * applications (#tracker/applications) and one application
 * (#tracker/application/<id>). T5 adds more views through addView().
 *
 * The pure helpers are exported for tests/test_tracker_site.py when the file
 * is loaded with Node's require().
 */
"use strict";

const SemiTracker = (() => {
  // ------------------------------------------------------------ constants
  const DEFAULT_STATUSES = ["Saved", "Applied", "Assessment", "Interview", "Offer", "Rejected",
                            "Withdrawn", "No response"];
  const CLOSED_STATUSES = ["Rejected", "Withdrawn"];        // no follow-up reminders
  const UNTRACKED = "none";                                // jobs filter: no record yet
  const ACCEPT = [".pdf", ".docx", ".doc", ".rtf", ".odt", ".txt", ".md"];
  const MAX_FILE_BYTES = 20 * 1024 * 1024;
  const KINDS = [["cv", "CV"], ["cover_letter", "Cover letter"], ["other", "Other"]];
  const KIND_LABEL = {cv: "CV", cover_letter: "Cover letter", other: "Other file"};
  const PREVIEW_EXT = [".docx", ".txt", ".md"];
  const SNOOZE_DAYS = 7;
  const SEARCH_DEBOUNCE_MS = 250;
  const TOAST_MS = 7000;
  const HASH_PREFIX = "#tracker/";
  const DEFAULT_PAGES_URL = "https://nguyendangdrexel.github.io/semi-jobs/";   // TRACKER_SPEC T0
  const MARKS_FILE_MAX = 8 * 1024 * 1024;   // api.JSON_LIMIT
  const DAY_MS = 86400000;
  const APP_SORTS = ["date", "company", "title", "status", "cv", "follow_up"];
  const ATTENTION_TITLES = {
    interview_soon: "Interviews in the next 7 days",
    follow_up_due: "Follow-ups due",
    stale: "Waiting with no change",
    saved_posting_closed: "Saved jobs whose posting closed",
  };
  const ATTENTION_ORDER = ["interview_soon", "follow_up_due", "stale", "saved_posting_closed"];
  const SEARCH_FIELDS = {company: "Company", title: "Title", notes: "Notes",
                         jd: "Job description", contact: "Contact"};
  // Markdown renderer limits: a hostile or huge JD can not hang the page.
  const MD_MAX_CHARS = 2000000;
  const MD_MAX_DEPTH = 12;
  const MD_SCAN = 4000;            // how far a link / emphasis / code span closer is looked for
  const MD_INLINE_MAX = 200000;    // longer paragraphs are shown as plain text

  const str = (v) => (v === null || v === undefined ? "" : String(v));
  const has = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);
  const collator = new Intl.Collator(undefined, {sensitivity: "base", numeric: true});
  const enc = encodeURIComponent;

  // ------------------------------------------------------------ links

  /** The URL if it is an absolute http(s) link (or mailto when allowed), else null. */
  function safeHref(url, allowMailto) {
    const s = str(url).trim();
    if (!s || s.length > 2000) return null;
    if (/[\s\u0000-\u001f\u007f<>"'`\\]/.test(s)) return null;
    if (/^https?:\/\/[^/?#@\s]+/i.test(s)) return s;
    if (allowMailto && /^mailto:[^/\s]/i.test(s)) return s;
    return null;
  }

  // ------------------------------------------------------------ Markdown -> blocks
  //
  // A small CommonMark subset, enough for scraper/jd.py's output and pasted
  // text: ATX/setext headings, paragraphs (every line break kept), lists
  // (nested), fenced code, block quotes, rules, pipe tables; inline
  // backslash escapes, code spans, **strong**, *em*, links. Raw HTML is text.
  // Images are never shown (their alt text is kept). The result is plain
  // data; renderMarkdown() turns it into DOM nodes.

  const ASCII_PUNCT = /[!-/:-@[-`{-~]/;
  const RE_FENCE = /^ {0,3}(`{3,}|~{3,})(.*)$/;
  const RE_ATX = /^ {0,3}(#{1,6})(?:[ \t]+(.*)|[ \t]*)$/;
  const RE_HR = /^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$/;
  const RE_QUOTE = /^ {0,3}> ?(.*)$/;
  const RE_ITEM = /^( {0,3})([-*+]|\d{1,9}[.)])( +|$)(.*)$/;
  const RE_SETEXT = /^ {0,3}(=+|-+)[ \t]*$/;
  const RE_TABLE_SEP = /^ {0,3}\|?[ \t]*:?-+:?[ \t]*(\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$/;

  const isBlank = (line) => !/\S/.test(line);
  const indentOf = (line) => /^ */.exec(line)[0].length;

  function expandTabs(line) {
    if (line.indexOf("\t") < 0) return line;
    let out = "";
    for (const c of line) out += c === "\t" ? " ".repeat(4 - (out.length % 4)) : c;
    return out;
  }

  function fenceOpen(line) {
    const m = RE_FENCE.exec(line);
    if (!m || (m[1][0] === "`" && m[2].indexOf("`") >= 0)) return null;
    return m;
  }

  function isBlockStart(line) {
    return Boolean(fenceOpen(line) || RE_ATX.test(line) || RE_HR.test(line) || RE_QUOTE.test(line));
  }

  const itemMatch = (line) => RE_ITEM.exec(line);

  function isTableStart(lines, i) {
    return i + 1 < lines.length && lines[i].indexOf("|") >= 0
      && lines[i + 1].indexOf("|") >= 0 && lines[i + 1].indexOf("-") >= 0
      && RE_TABLE_SEP.test(lines[i + 1]);
  }

  function splitRow(line) {
    let s = line.trim();
    if (s.startsWith("|")) s = s.slice(1);
    if (s.endsWith("|") && !s.endsWith("\\|")) s = s.slice(0, -1);
    const cells = [];
    let cur = "";
    for (let k = 0; k < s.length; k++) {
      if (s[k] === "\\" && s[k + 1] === "|") {
        cur += "\\|";
        k++;
      } else if (s[k] === "|") {
        cells.push(cur.trim());
        cur = "";
      } else {
        cur += s[k];
      }
    }
    cells.push(cur.trim());
    return cells.slice(0, 50);
  }

  function inlineOf(text) {
    if (text.length > MD_INLINE_MAX) {
      return [{type: "text", text: text.replace(/\\([!-/:-@[-`{-~])/g, "$1")}];
    }
    return parseInline(text, 0, false);
  }

  function parseBlocks(lines, depth) {
    const out = [];
    const n = lines.length;
    let para = null;
    const flush = () => {
      if (para) out.push({type: "paragraph", children: inlineOf(para.join("\n"))});
      para = null;
    };
    let i = 0;
    while (i < n) {
      const line = lines[i];
      if (isBlank(line)) {
        flush();
        i++;
        continue;
      }
      let m = fenceOpen(line);
      if (m) {
        flush();
        const fence = m[1];
        const indent = indentOf(line);
        const body = [];
        i++;
        while (i < n) {
          const c = RE_FENCE.exec(lines[i]);
          if (c && c[1][0] === fence[0] && c[1].length >= fence.length && !c[2].trim()) {
            i++;
            break;
          }
          body.push(lines[i].slice(Math.min(indent, indentOf(lines[i]))));
          i++;
        }
        out.push({type: "code", text: body.join("\n")});
        continue;
      }
      if ((m = RE_ATX.exec(line))) {
        flush();
        const text = str(m[2]).replace(/(^|[ \t]+)#+[ \t]*$/, "").trim();
        out.push({type: "heading", level: m[1].length, children: inlineOf(text)});
        i++;
        continue;
      }
      if (para && (m = RE_SETEXT.exec(line))) {
        out.push({type: "heading", level: m[1][0] === "=" ? 1 : 2,
                  children: inlineOf(para.join("\n").trim())});
        para = null;
        i++;
        continue;
      }
      if (RE_HR.test(line)) {
        flush();
        out.push({type: "hr"});
        i++;
        continue;
      }
      if (RE_QUOTE.test(line)) {
        flush();
        const inner = [];
        while (i < n && !isBlank(lines[i])) {
          const q = RE_QUOTE.exec(lines[i]);
          if (q) inner.push(q[1]);
          else if (isBlockStart(lines[i]) || itemMatch(lines[i])) break;
          else inner.push(lines[i]);           // lazy continuation
          i++;
        }
        out.push(depth < MD_MAX_DEPTH ? {type: "quote", children: parseBlocks(inner, depth + 1)}
          : {type: "paragraph", children: inlineOf(inner.join("\n"))});
        continue;
      }
      m = itemMatch(line);
      // A list item interrupts a paragraph only when it is not empty and an
      // ordered one starts at 1 (as in CommonMark).
      if (m && (!para || (m[4].trim() && (!/\d/.test(m[2]) || parseInt(m[2], 10) === 1)))) {
        flush();
        const res = parseList(lines, i, depth);
        out.push(res.block);
        i = res.next;
        continue;
      }
      if (isTableStart(lines, i)) {
        flush();
        const head = splitRow(lines[i]);
        const rows = [];
        i += 2;
        while (i < n && !isBlank(lines[i]) && lines[i].indexOf("|") >= 0 && rows.length < 2000) {
          rows.push(splitRow(lines[i]).map(inlineOf));
          i++;
        }
        out.push({type: "table", head: head.map(inlineOf), rows});
        continue;
      }
      if (!para) para = [];
      para.push(line.trim());
      i++;
    }
    flush();
    return out;
  }

  function parseList(lines, start, depth) {
    const first = itemMatch(lines[start]);
    const ordered = /\d/.test(first[2]);
    const delim = ordered ? first[2].slice(-1) : first[2];
    const sameKind = (m) => m && /\d/.test(m[2]) === ordered
      && (ordered ? m[2].slice(-1) : m[2]) === delim;
    const items = [];
    const n = lines.length;
    let i = start;
    while (i < n) {
      const m = itemMatch(lines[i]);
      if (!sameKind(m)) break;
      const spaces = m[3].length;
      const pad = spaces >= 1 && spaces <= 4 ? spaces : 1;
      const contentIndent = m[1].length + m[2].length + pad;
      const body = [spaces > 4 ? m[3].slice(1) + m[4] : m[4]];
      i++;
      while (i < n) {
        const line = lines[i];
        if (isBlank(line)) {
          let j = i + 1;
          while (j < n && isBlank(lines[j])) j++;
          if (j < n && indentOf(lines[j]) >= contentIndent) {
            for (; i < j; i++) body.push("");
            continue;
          }
          break;
        }
        if (indentOf(line) >= contentIndent) {
          body.push(line.slice(contentIndent));
          i++;
          continue;
        }
        if (itemMatch(line) || isBlockStart(line)) break;
        body.push(line.trim());                // lazy continuation
        i++;
      }
      items.push(depth < MD_MAX_DEPTH ? parseBlocks(body, depth + 1)
        : [{type: "paragraph", children: inlineOf(body.join("\n"))}]);
      if (i < n && isBlank(lines[i])) {
        let j = i;
        while (j < n && isBlank(lines[j])) j++;
        if (j < n && sameKind(itemMatch(lines[j]))) {
          i = j;
          continue;
        }
        break;
      }
    }
    return {block: {type: "list", ordered, start: ordered ? parseInt(first[2], 10) : null, items},
            next: i};
  }

  // ------------------------------------------------------------ Markdown inline

  function backtickRun(s, i) {
    let j = i;
    while (s[j] === "`") j++;
    return j - i;
  }

  /** Start of the next backtick run of exactly `run` backticks at or after `from`, or -1. */
  function backtickClose(s, from, run) {
    const end = Math.min(s.length, from + MD_SCAN);
    let j = from;
    while (j < end) {
      const k = s.indexOf("`", j);
      if (k < 0 || k >= end) return -1;
      const r = backtickRun(s, k);
      if (r === run) return k;
      j = k + r;
    }
    return -1;
  }

  /** [label](dest "title") starting at s[i] === "[" -> {label, dest, end} or null. */
  function linkAt(s, i) {
    const limit = Math.min(s.length, i + MD_SCAN);
    let depth = 0;
    let j = i;
    let close = -1;
    while (j < limit) {
      const c = s[j];
      if (c === "\\") {
        j += 2;
        continue;
      }
      if (c === "`") {
        const run = backtickRun(s, j);
        const e = backtickClose(s, j + run, run);
        j = e >= 0 ? e + run : j + run;
        continue;
      }
      if (c === "[") depth++;
      else if (c === "]" && --depth === 0) {
        close = j;
        break;
      }
      j++;
    }
    if (close < 0 || s[close + 1] !== "(") return null;
    let k = close + 2;
    while (k < s.length && /[ \t\n]/.test(s[k])) k++;
    let dest = "";
    if (s[k] === "<") {
      const e = s.indexOf(">", k + 1);
      if (e < 0 || e - k > MD_SCAN || /[\n<]/.test(s.slice(k + 1, e))) return null;
      dest = s.slice(k + 1, e);
      k = e + 1;
    } else {
      const st = k;
      let par = 0;
      while (k < s.length && k - st < MD_SCAN) {
        const c = s[k];
        if (c === "\\" && k + 1 < s.length) {
          k += 2;
          continue;
        }
        if (c === "(") par++;
        else if (c === ")") {
          if (par === 0) break;
          par--;
        } else if (/\s/.test(c)) break;
        k++;
      }
      dest = s.slice(st, k);
    }
    while (k < s.length && /[ \t\n]/.test(s[k])) k++;
    if (s[k] === '"' || s[k] === "'" || s[k] === "(") {
      const e = s.indexOf(s[k] === "(" ? ")" : s[k], k + 1);
      if (e < 0 || e - k > MD_SCAN) return null;
      k = e + 1;
      while (k < s.length && /[ \t\n]/.test(s[k])) k++;
    }
    if (s[k] !== ")") return null;
    return {label: s.slice(i + 1, close), dest: dest.replace(/\\([!-/:-@[-`{-~])/g, "$1"),
            end: k + 1};
  }

  const ALNUM = /[\p{L}\p{N}]/u;

  /** **strong** / *em* (or with _) starting at s[i] -> {node, end} or null. */
  function emphasisAt(s, i, depth, noLinks) {
    const c = s[i];
    let r = 0;
    while (s[i + r] === c) r++;
    if (r > 3 || depth >= MD_MAX_DEPTH) return null;
    const size = r >= 2 ? 2 : 1;
    const after = s[i + size];
    if (after === undefined || /\s/.test(after)) return null;
    if (c === "_" && i > 0 && ALNUM.test(s[i - 1])) return null;       // snake_case
    const end = Math.min(s.length, i + size + MD_SCAN);
    let j = i + size;
    while (j < end) {
      const ch = s[j];
      if (ch === "\\") {
        j += 2;
        continue;
      }
      if (ch === "`") {
        const br = backtickRun(s, j);
        const e = backtickClose(s, j + br, br);
        j = e >= 0 ? e + br : j + br;
        continue;
      }
      if (ch === c) {
        let rr = 0;
        while (s[j + rr] === c) rr++;
        const fits = size === 2 ? rr >= 2 : rr === 1 || rr === 3;
        const closeAt = size === 2 && rr > 2 ? j + rr - 2 : j;
        if (fits && closeAt > i + size && !/\s/.test(s[closeAt - 1])
            && !(c === "_" && ALNUM.test(s[closeAt + size] || ""))) {
          const inner = s.slice(i + size, closeAt);
          if (inner.trim()) {
            return {node: {type: size === 2 ? "strong" : "em",
                           children: parseInline(inner, depth + 1, noLinks)},
                    end: closeAt + size};
          }
        }
        j += rr;
        continue;
      }
      j++;
    }
    return null;
  }

  function textOf(nodes) {
    let out = "";
    for (const n of nodes) {
      if (n.type === "text" || n.type === "code") out += n.text;
      else if (n.type === "br") out += " ";
      else if (n.children) out += textOf(n.children);
    }
    return out;
  }

  function parseInline(s, depth, noLinks) {
    const out = [];
    let buf = "";
    const flushText = () => {
      if (buf) out.push({type: "text", text: buf});
      buf = "";
    };
    const n = s.length;
    let i = 0;
    while (i < n) {
      const c = s[i];
      if (c === "\\") {
        const nx = s[i + 1];
        if (nx === "\n") {
          flushText();
          out.push({type: "br"});
          i += 2;
        } else if (nx !== undefined && ASCII_PUNCT.test(nx)) {
          buf += nx;
          i += 2;
        } else {
          buf += c;
          i++;
        }
        continue;
      }
      if (c === "\n") {
        flushText();
        out.push({type: "br"});
        i++;
        continue;
      }
      if (c === "`") {
        const run = backtickRun(s, i);
        const close = backtickClose(s, i + run, run);
        if (close >= 0) {
          flushText();
          let code = s.slice(i + run, close).replace(/\n/g, " ");
          if (code.length > 2 && code[0] === " " && code[code.length - 1] === " " && code.trim()) {
            code = code.slice(1, -1);
          }
          out.push({type: "code", text: code});
          i = close + run;
        } else {
          buf += s.slice(i, i + run);
          i += run;
        }
        continue;
      }
      if (c === "!" && s[i + 1] === "[") {
        const img = linkAt(s, i + 1);
        if (img) {                             // images are never shown: alt text only
          buf += textOf(parseInline(img.label, depth + 1, true));
          i = img.end;
          continue;
        }
        buf += c;
        i++;
        continue;
      }
      if (c === "[" && !noLinks && depth < MD_MAX_DEPTH) {
        const link = linkAt(s, i);
        if (link) {
          flushText();
          const children = parseInline(link.label, depth + 1, true);
          const href = safeHref(link.dest, true);
          out.push(href ? {type: "link", href, children} : {type: "span", children});
          i = link.end;
          continue;
        }
      }
      if (c === "*" || c === "_") {
        const em = emphasisAt(s, i, depth, noLinks);
        if (em) {
          flushText();
          out.push(em.node);
          i = em.end;
          continue;
        }
        let j = i;
        while (s[j] === c) j++;
        buf += s.slice(i, j);
        i = j;
        continue;
      }
      buf += c;
      i++;
    }
    flushText();
    return out;
  }

  /** Markdown text -> a list of plain-data blocks (see renderMarkdown). */
  function parseMarkdown(md) {
    let s = str(md);
    if (s.length > MD_MAX_CHARS) s = s.slice(0, MD_MAX_CHARS);
    s = s.replace(/\r\n?/g, "\n").replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/g, "");
    return parseBlocks(s.split("\n").map(expandTabs), 0);
  }

  // ------------------------------------------------------------ search highlighting

  /** Words of a search query, as apptracker/index.py query_tokens splits them. */
  function searchTerms(q) {
    const out = [];
    for (const m of str(q).toLowerCase().matchAll(/[\p{L}\p{N}_]+/gu)) {
      if (!out.includes(m[0])) out.push(m[0]);
      if (out.length >= 20) break;
    }
    return out;
  }

  const termRegexCache = new Map();

  function termRegex(terms) {
    const key = terms.join("\u0000");
    let re = termRegexCache.get(key);
    if (!re) {
      const alt = terms.slice().sort((a, b) => b.length - a.length)
        .map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
      // word starts only, like the FTS5 prefix search
      re = new RegExp("(?<![\\p{L}\\p{N}_])(?:" + alt + ")", "giu");
      if (termRegexCache.size > 50) termRegexCache.clear();
      termRegexCache.set(key, re);
    }
    re.lastIndex = 0;
    return re;
  }

  /** text -> [{text, match}] with every word start that matches a search term marked. */
  function highlightSegments(text, terms) {
    const s = str(text);
    const list = (terms || []).filter((t) => typeof t === "string" && t);
    if (!s) return [];
    if (!list.length) return [{text: s, match: false}];
    const re = termRegex(list);
    const out = [];
    let last = 0;
    let m;
    while ((m = re.exec(s)) !== null) {
      if (m.index > last) out.push({text: s.slice(last, m.index), match: false});
      out.push({text: m[0], match: true});
      last = m.index + m[0].length;
    }
    if (last < s.length) out.push({text: s.slice(last), match: false});
    return out;
  }

  /** Appends text to parent as text nodes and <mark>s. No HTML is parsed. */
  function appendHighlighted(parent, text, terms, doc) {
    const d = doc || parent.ownerDocument || document;
    for (const seg of highlightSegments(text, terms)) {
      if (seg.match) {
        const mark = d.createElement("mark");
        mark.textContent = seg.text;
        parent.appendChild(mark);
      } else {
        parent.appendChild(d.createTextNode(seg.text));
      }
    }
    return parent;
  }

  /** The server's snippet parts [{text, match}] as text nodes and <mark>s. */
  function appendParts(parent, parts, doc) {
    const d = doc || parent.ownerDocument || document;
    for (const p of Array.isArray(parts) ? parts : []) {
      if (!p || typeof p !== "object") continue;
      if (p.match) {
        const mark = d.createElement("mark");
        mark.textContent = str(p.text);
        parent.appendChild(mark);
      } else {
        parent.appendChild(d.createTextNode(str(p.text)));
      }
    }
    return parent;
  }

  // ------------------------------------------------------------ Markdown -> DOM

  function inlineInto(parent, nodes, d, terms) {
    for (const n of nodes) {
      if (n.type === "text") appendHighlighted(parent, n.text, terms, d);
      else if (n.type === "br") parent.appendChild(d.createElement("br"));
      else if (n.type === "code") {
        parent.appendChild(appendHighlighted(d.createElement("code"), n.text, terms, d));
      } else if (n.type === "strong" || n.type === "em") {
        const node = d.createElement(n.type);
        inlineInto(node, n.children, d, terms);
        parent.appendChild(node);
      } else if (n.type === "link") {
        const href = safeHref(n.href, true);
        if (!href) {
          inlineInto(parent, n.children, d, terms);
          continue;
        }
        const a = d.createElement("a");
        a.href = href;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        inlineInto(a, n.children, d, terms);
        parent.appendChild(a);
      } else if (n.type === "span") {
        inlineInto(parent, n.children, d, terms);
      }
    }
    return parent;
  }

  function blockInto(parent, b, d, terms) {
    let node = null;
    if (b.type === "heading") {
      node = d.createElement("h" + Math.min(6, b.level + 2));   // below the page's own h2
      node.className = "md-h md-h" + b.level;
      inlineInto(node, b.children, d, terms);
    } else if (b.type === "paragraph") {
      node = inlineInto(d.createElement("p"), b.children, d, terms);
    } else if (b.type === "code") {
      node = d.createElement("pre");
      node.appendChild(appendHighlighted(d.createElement("code"), b.text, terms, d));
    } else if (b.type === "hr") {
      node = d.createElement("hr");
    } else if (b.type === "quote") {
      node = d.createElement("blockquote");
      for (const c of b.children) blockInto(node, c, d, terms);
    } else if (b.type === "list") {
      node = d.createElement(b.ordered ? "ol" : "ul");
      if (b.ordered && b.start !== null && b.start !== 1) node.setAttribute("start", String(b.start));
      for (const item of b.items) {
        const li = d.createElement("li");
        if (item.length === 1 && item[0].type === "paragraph") inlineInto(li, item[0].children, d, terms);
        else for (const c of item) blockInto(li, c, d, terms);
        node.appendChild(li);
      }
    } else if (b.type === "table") {
      node = d.createElement("div");
      node.className = "md-table";
      const table = d.createElement("table");
      const thead = d.createElement("thead");
      const hr = d.createElement("tr");
      for (const cell of b.head) hr.appendChild(inlineInto(d.createElement("th"), cell, d, terms));
      thead.appendChild(hr);
      const tbody = d.createElement("tbody");
      for (const row of b.rows) {
        const tr = d.createElement("tr");
        for (const cell of row) tr.appendChild(inlineInto(d.createElement("td"), cell, d, terms));
        tbody.appendChild(tr);
      }
      table.append(thead, tbody);
      node.appendChild(table);
    }
    if (node) parent.appendChild(node);
  }

  /** Saved JD Markdown -> a DocumentFragment, built only with createElement /
   *  textContent. terms: words to highlight. */
  function renderMarkdown(md, terms, doc) {
    const d = doc || document;
    const frag = d.createDocumentFragment();
    for (const b of parseMarkdown(md)) blockInto(frag, b, d, terms || []);
    return frag;
  }

  // ------------------------------------------------------------ dates

  function realDay(s) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(str(s));
    if (!m) return false;
    const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]));
    return d.getUTCFullYear() === +m[1] && d.getUTCMonth() === +m[2] - 1 && d.getUTCDate() === +m[3];
  }

  /** The local calendar date of `date` as "YYYY-MM-DD". */
  function isoDate(date) {
    const p = (n) => String(n).padStart(2, "0");
    return date.getFullYear() + "-" + p(date.getMonth() + 1) + "-" + p(date.getDate());
  }

  function addDays(iso, n) {
    if (!realDay(iso)) return null;
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
    return new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]) + n * DAY_MS).toISOString().slice(0, 10);
  }

  const dayFmt = new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric", timeZone: "UTC"});
  const dayYearFmt = new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric",
                                                         year: "numeric", timeZone: "UTC"});
  const dateTimeFmt = new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric",
                                                          year: "numeric", hour: "numeric",
                                                          minute: "2-digit", timeZone: "UTC"});

  /** "2026-12-22" -> "Dec 22" (same year as todayIso) or "Dec 22, 2025". */
  function fmtDay(iso, todayIso) {
    const s = str(iso).slice(0, 10);
    if (!realDay(s)) return str(iso);
    const d = new Date(s + "T00:00:00Z");
    const same = str(todayIso).slice(0, 4) === s.slice(0, 4);
    return (same ? dayFmt : dayYearFmt).format(d);
  }

  /** A local "YYYY-MM-DDTHH:MM[:SS]" (no zone) -> "Dec 22, 2026, 2:05 PM". */
  function fmtDateTime(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}))?/.exec(str(iso));
    if (!m) return str(iso);
    if (m[4] === undefined) return fmtDay(iso, "");
    const t = Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]);
    return Number.isFinite(t) ? dateTimeFmt.format(new Date(t)) : str(iso);
  }

  /** "YYYY-MM-DDTHH:MM" for <input type=datetime-local>, or "" if not valid. */
  function interviewValue(s) {
    const v = str(s).trim().slice(0, 16);
    return /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(v) && realDay(v.slice(0, 10))
      && +v.slice(11, 13) < 24 && +v.slice(14, 16) < 60 ? v : "";
  }

  // ------------------------------------------------------------ applications (pure)

  const snapOf = (app) => (app && app.job_snapshot && typeof app.job_snapshot === "object"
    ? app.job_snapshot : {});

  /** True when the record means "I applied": not Saved, and Withdrawn only if
   *  it had been applied before. */
  function isApplied(app) {
    if (!app) return false;
    if (app.status === "Saved") return false;
    if (app.status === "Withdrawn") return Boolean(app.date_applied);
    return true;
  }

  /** The day a record belongs to for date filters: applied, else saved. */
  function dayOf(app) {
    return str(app.date_applied) || str(app.created_at).slice(0, 10);
  }

  function cvName(app) {
    return app.cv ? str(app.cv.name || app.cv.original_name || app.cv.file) : "";
  }

  /** New array sorted by "date" (applied), "company", "title", "status", "cv"
   *  or "follow_up"; empty values last in both directions. */
  function sortApps(list, key, dir, statuses) {
    const k = APP_SORTS.includes(key) ? key : "date";
    const sign = dir === "asc" ? 1 : -1;
    const order = statuses || DEFAULT_STATUSES;
    const value = {
      date: (a) => str(a.date_applied),
      company: (a) => str(snapOf(a).company),
      title: (a) => str(snapOf(a).title),
      status: (a) => {
        const i = order.indexOf(a.status);
        return i < 0 ? order.length : i;
      },
      cv: (a) => cvName(a),
      follow_up: (a) => str(a.follow_up),
    }[k];
    const tie = (a, b) => (str(b.created_at) < str(a.created_at) ? -1
      : str(b.created_at) > str(a.created_at) ? 1 : str(a.id) < str(b.id) ? -1 : 1);
    return list.slice().sort((a, b) => {
      const va = value(a);
      const vb = value(b);
      const ea = va === "";
      const eb = vb === "";
      if (ea || eb) return ea && eb ? tie(a, b) : ea ? 1 : -1;
      const c = typeof va === "number" ? va - vb : collator.compare(va, vb);
      return c !== 0 ? sign * c : tie(a, b);
    });
  }

  /** f: {status, from, to}; dates are "YYYY-MM-DD" and inclusive. */
  function filterApps(list, f) {
    const status = f && f.status ? f.status : "";
    const from = f && realDay(f.from) ? f.from : "";
    const to = f && realDay(f.to) ? f.to : "";
    return list.filter((a) => {
      if (status && a.status !== status) return false;
      if (from || to) {
        const d = dayOf(a);
        if (!d || (from && d < from) || (to && d > to)) return false;
      }
      return true;
    });
  }

  /** [{status, count}] in the statuses' order (unknown ones after), only > 0. */
  function statusCounts(list, statuses) {
    const counts = new Map();
    for (const a of list) counts.set(a.status, (counts.get(a.status) || 0) + 1);
    const order = (statuses || DEFAULT_STATUSES).slice();
    for (const s of counts.keys()) if (!order.includes(s)) order.push(s);
    return order.filter((s) => counts.get(s)).map((s) => ({status: s, count: counts.get(s)}));
  }

  /** Needs-attention items grouped by kind, most urgent group first. */
  function attentionGroups(items) {
    const groups = new Map();
    for (const it of Array.isArray(items) ? items : []) {
      if (!it || typeof it !== "object" || !it.id) continue;
      const kind = has(ATTENTION_TITLES, it.kind) ? it.kind : "other";
      if (!groups.has(kind)) groups.set(kind, []);
      groups.get(kind).push(it);
    }
    const order = ATTENTION_ORDER.concat(["other"]);
    return order.filter((k) => groups.has(k))
      .map((k) => ({kind: k, title: ATTENTION_TITLES[k] || "Other", items: groups.get(k)}));
  }

  /** The fields of a jobs.json row that POST /api/applications takes as `job`. */
  function jobSnapshot(job) {
    const j = job || {};
    return {id: str(j.id), company: str(j.company), title: str(j.title),
            location: str(j.location) || null, url: safeHref(j.url) || "",
            posted: j.posted ? str(j.posted) : null, category: str(j.category) || null,
            tags: Array.isArray(j.tags) ? j.tags.map(str) : [], type: str(j.type) || null};
  }

  // ------------------------------------------------------------ files (pure)

  function extOf(name) {
    const m = /(\.[^./\\]+)$/.exec(str(name).trim().toLowerCase());
    return m ? m[1] : "";
  }

  function fmtSize(bytes) {
    const n = Number(bytes) || 0;
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return Math.round(n / 1024) + " KB";
    return (n / (1024 * 1024)).toFixed(n < 10 * 1024 * 1024 ? 1 : 0) + " MB";
  }

  /** null if the file may be uploaded, else why not (the server checks again). */
  function checkFile(name, size) {
    const ext = extOf(name);
    if (!ACCEPT.includes(ext)) {
      return str(name) + ": " + (ext ? ext + " files are" : "files without an extension are")
        + " not accepted. Use PDF, Word (.docx, .doc), RTF, ODT, TXT or Markdown.";
    }
    if (!(Number(size) > 0)) return str(name) + " is empty.";
    if (size > MAX_FILE_BYTES) return str(name) + " is " + fmtSize(size) + "; files may be at most 20 MB.";
    return null;
  }

  function guessKind(name, hasCv) {
    if (!hasCv) return "cv";
    return /cover|anschreiben|motivation/i.test(str(name)) ? "cover_letter" : "other";
  }

  // ------------------------------------------------------------ errors

  /** A message for people from an API error. status 0 = no answer; body is
   *  the parsed JSON error ({error, code?}) or null when it was not JSON. */
  function friendlyError(status, body) {
    const b = body && typeof body === "object" ? body : null;
    const code = b ? str(b.code) : "";
    const msg = b ? str(b.error).slice(0, 300) : "";
    if (status === 0) {
      return "Can't reach the tracker. Is it still running? Start it again"
        + " (python -m apptracker), then reload this page.";
    }
    if (code === "internal" && msg) return endSentence(msg);   // the server's own generic text
    if (status >= 500 || code === "internal") {
      return "Something went wrong on the tracker (HTTP " + status + ")"
        + (msg && code !== "internal" ? ": " + msg : "") + ".";
    }
    if (status === 403) {
      if (code === "bad_token") return "This page belongs to an earlier start of the tracker. Reload the page.";
      if (code === "bad_host" || code === "bad_origin") {
        return "The tracker refused the request (address check). Open the tracker at the"
          + " address it printed, such as http://127.0.0.1:8766/.";
      }
      return "The tracker refused the request. Reload the page.";
    }
    if (status === 409) {
      if (code === "duplicate") return "This job is already tracked.";
      if (code === "setup_required") {
        return "The tracker has no data folder yet. Choose one with \"Set up the tracker\" or in Settings.";
      }
      if (code === "file_in_use") {
        return "A file of this application is open in another program (Word, Acrobat, OneDrive…)."
          + " Close it and try again.";
      }
      return msg ? endSentence(msg) : "That conflicts with the saved data. Reload and try again.";
    }
    if (status === 413) return "That file is too large: files may be at most 20 MB.";
    if (status === 415) {
      return "That file was not accepted" + (msg ? " (" + msg + ")" : "")
        + ". Use PDF, Word (.docx, .doc), RTF, ODT, TXT or Markdown.";
    }
    if (status === 404) {
      return code === "not_found" || !msg ? "Not found; it may have been deleted. Reload the page." : endSentence(msg);
    }
    if (status === 400 && msg) return "Not saved: " + endSentence(msg);
    return "Something went wrong on the tracker (HTTP " + status + ")" + (msg ? ": " + msg : "") + ".";
  }

  /** "1 application", "2 applications" (many defaults to one + "s"). */
  function plural(n, one, many) {
    return n + " " + (n === 1 ? one : many || one + "s");
  }

  function endSentence(s) {
    return /[.!?)]$/.test(s) ? s : s + ".";
  }

  const FIELD_KEYS = ["date_applied", "follow_up", "contact", "notes"];

  /** The application fields that differ between two {date_applied, follow_up,
   *  contact, notes} objects (empty and null are the same), or null. */
  function changedFields(before, after) {
    const b = before || {};
    const a = after || {};
    const norm = (v) => (v === null || v === undefined ? "" : String(v));
    const out = {};
    for (const k of FIELD_KEYS) {
      if (!(k in a)) continue;
      if (norm(a[k]) !== norm(b[k])) out[k] = (k === "date_applied" || k === "follow_up") && !a[k] ? null : a[k];
    }
    return Object.keys(out).length ? out : null;
  }

  /** Two `jd` payloads ({markdown} or {text}) are the same text of the same kind. */
  function sameJd(x, y) {
    if (!x || !y) return !x && !y;
    return x.markdown === y.markdown && x.text === y.text;
  }

  /** The Settings statuses box (one per line) -> {list} or {error}. The same
   *  rules as settings.validate: 1-40 characters, no control characters, no
   *  duplicates, Saved and Applied kept, at most 50. */
  function parseStatuses(text) {
    const list = [];
    for (const raw of str(text).split(/\r?\n/)) {
      const s = raw.trim();
      if (!s) continue;
      if (s.length > 40) return {error: "\"" + s.slice(0, 40) + "…\" is too long (40 characters at most)."};
      if (/[\u0000-\u001f\u007f]/.test(s)) return {error: "Status names cannot hold control characters."};
      if (list.includes(s)) return {error: "\"" + s + "\" is listed twice."};
      list.push(s);
    }
    for (const needed of ["Saved", "Applied"]) {
      if (!list.includes(needed)) return {error: "Keep \"" + needed + "\": the tracker needs it."};
    }
    if (list.length > 50) return {error: "At most 50 statuses."};
    return {list};
  }

  /** "N new, M already tracked, K unknown" for a /api/marks/plan answer. */
  function marksPlanSummary(plan) {
    const n = (k) => (plan && Array.isArray(plan[k]) ? plan[k].length : 0);
    return n("create") + " new, " + n("skip") + " already tracked, " + n("unknown") + " unknown";
  }

  /** A published-site address cleaned exactly like apptracker/settings.py
   *  clean_pages_url: "https://host[:port]/path/", or "" when it is empty or
   *  not accepted (not https, a user name or password, a backslash, space or
   *  control character, a query or fragment, a host that is not a DNS name, a
   *  bad port, a path with other than A-Z a-z 0-9 . _ ~ % / -). */
  function pagesUrl(s) {
    const raw = str(s).trim();
    if (!raw || raw.length > 2000 || /[\\\s\u0000-\u001f\u007f?#]/.test(raw)) return "";
    if (!/^https:\/\//i.test(raw)) return "";
    const rest = raw.slice(8);
    const slash = rest.indexOf("/");
    const netloc = slash < 0 ? rest : rest.slice(0, slash);
    const path = slash < 0 ? "/" : rest.slice(slash);
    if (netloc.includes("@")) return "";
    const m = /^([^:]*)(?::(\d*))?$/.exec(netloc);
    if (!m) return "";
    const host = m[1].toLowerCase().replace(/\.+$/, "");
    const port = m[2] ? Number(m[2]) : null;
    if (!/^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$/.test(host)) {
      return "";
    }
    const last = host.slice(host.lastIndexOf(".") + 1);
    if (/^\d+$/.test(last) || /^0x[0-9a-f]*$/.test(last)) return "";   // an IPv4 address, not a name
    if (port !== null && !(port >= 1 && port <= 65535)) return "";
    if (!/^\/[A-Za-z0-9._~%/-]*$/.test(path)) return "";
    return "https://" + (port === null || port === 443 ? host : host + ":" + port)
      + (path.endsWith("/") ? path : path + "/");
  }


  class ApiError extends Error {
    constructor(status, body) {
      super(friendlyError(status, body));
      this.status = status;
      this.body = body && typeof body === "object" ? body : {};
      this.code = str(this.body.code);
    }
  }

  // ================================================================ the page
  // Everything below runs only after boot() found a valid window.TRACKER.

  let cfg = null;
  let host = null;
  let booted = false;
  let stopped = false;
  let statuses = DEFAULT_STATUSES.slice();
  let setupState = null;
  let needsSetup = false;
  let appsLoaded = false;
  let jobsLoaded = true;
  let apps = [];
  const byId = new Map();
  const byJob = new Map();
  let attention = [];
  let attentionError = "";
  const rowCells = new Map();       // job id -> its status cell (to update in place)
  const busy = new Set();           // job ids / app ids with a request in flight
  const ui = {};
  const views = new Map();          // name -> {button, count, section, show(id)}
  let current = {view: "jobs", id: null};
  const appsQuery = {q: "", status: "", from: "", to: ""};
  const appsSort = {key: "date", dir: "desc"};
  let search = null;                // {q, hits: Map(id -> result), terms}
  let searchSeq = 0;
  let searchTimer = 0;
  let detail = null;                // full view of the open application
  let detailSeq = 0;
  let jdTerms = null;               // highlight words in the detail's JD
  const blobUrls = new Map();       // "<app id>/<file>" -> object URL (detail view only)
  const blobLoads = new Map();      // the same key -> its download in progress
  let blobGen = 0;                  // bumped when the detail view lets go of its blobs
  let attentionTimer = 0;
  let dialogSeq = 0;
  let focusDetailHeading = false;   // move focus to the detail's heading once it is rendered

  const $ = (id) => document.getElementById(id);
  const today = () => isoDate(new Date());

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function button(text, cls, onClick, label) {
    const b = el("button", cls || "btn", text);
    b.type = "button";
    if (label) b.setAttribute("aria-label", label);
    if (onClick) b.addEventListener("click", onClick);
    return b;
  }

  function option(value, text) {
    const o = el("option", "", text);
    o.value = value;
    return o;
  }

  function chip(status) {
    const c = el("span", "tr-chip", status);
    c.setAttribute("data-status", status);
    return c;
  }

  function badge(text, cls, title) {
    const b = el("span", "tr-badge " + (cls || ""), text);
    if (title) b.title = title;
    return b;
  }

  /** <div class=field><label for=id>text</label>control</div> */
  function field(labelText, control, id, cls) {
    const wrap = el("div", "field " + (cls || ""));
    control.id = id;
    const label = el("label", "", labelText);
    label.htmlFor = id;
    wrap.append(label, control);
    return wrap;
  }

  function input(type, value) {
    const i = el("input");
    i.type = type;
    if (value !== undefined && value !== null) i.value = value;
    return i;
  }

  function jobLabel(app, job) {
    const s = app ? snapOf(app) : job || {};
    return str(s.title || "(untitled)") + " at " + str(s.company || "?");
  }

  // ------------------------------------------------------------ API

  /** One /api call with the tracker token. body: object (JSON) or FormData.
   *  opts.blob: return a Blob instead of JSON. Throws ApiError. */
  async function api(method, path, body, opts) {
    if (stopped) throw new ApiError(0, null);
    const headers = {"X-Tracker-Token": cfg.token};
    let payload;
    if (typeof FormData !== "undefined" && body instanceof FormData) {
      payload = body;                          // the browser sets the multipart boundary
    } else if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      payload = JSON.stringify(body);
    }
    let r;
    try {
      r = await fetch(cfg.apiBase + path, {method, headers, body: payload, cache: "no-store",
                                           credentials: "same-origin"});
    } catch (e) {
      throw new ApiError(0, null);
    }
    if (!r.ok) {
      let data = null;
      try {
        data = await r.json();                 // a bare text/plain 500 is not JSON
      } catch (e) { /* data stays null */ }
      const err = new ApiError(r.status, data);
      if (err.code === "bad_token") showReloadBanner();
      throw err;
    }
    if (opts && opts.blob) return r.blob();
    try {
      return await r.json();
    } catch (e) {
      throw new ApiError(500, null);
    }
  }

  const appPath = (id, rest) => "/applications/" + enc(id) + (rest || "");

  // ------------------------------------------------------------ toasts, banners, dialogs

  function toast(text, kind, sticky) {
    if (!ui.toasts) return;
    const t = el("div", "tr-toast tr-toast-" + (kind || "info"));
    if (kind === "error") t.setAttribute("role", "alert");
    t.append(el("span", "tr-toast-text", text), button("×", "tr-x", () => t.remove(), "Dismiss"));
    ui.toasts.appendChild(t);
    if (!sticky && kind !== "error") setTimeout(() => t.remove(), TOAST_MS);
    while (ui.toasts.children.length > 5) ui.toasts.children[0].remove();
  }

  function toastError(e) {
    toast(e && e.message ? e.message : String(e), "error");
  }

  function showReloadBanner() {
    if (!ui.banner) return;
    ui.banner.hidden = false;
    ui.banner.textContent = "";
    ui.banner.append("This page belongs to an earlier start of the tracker. ",
                     button("Reload the page", "btn-small", () => window.location.reload()));
  }

  /** A modal <dialog>: {box, body, foot, close(result), onClose(fn), open(opener)}.
   *  beforeCancel(): return false (or a Promise of false) to keep it open. */
  function modal(titleText, cls, beforeCancel) {
    const d = el("dialog", "tr-dialog " + (cls || ""));
    const hid = "tr-dialog-h-" + (++dialogSeq);
    d.setAttribute("aria-labelledby", hid);
    const head = el("div", "tr-dialog-head");
    const h = el("h2", "", titleText);
    h.id = hid;
    const body = el("div", "tr-dialog-body");
    const foot = el("div", "tr-dialog-foot");
    let opener = null;
    let done = false;
    const closers = [];
    const finish = (result) => {
      if (done) return;
      done = true;
      try {
        if (d.open) d.close();
      } catch (e) { /* already closed */ }
      d.remove();
      for (const fn of closers) fn(result);
      if (opener && opener.isConnected && typeof opener.focus === "function") opener.focus();
    };
    const tryCancel = async () => {
      const ok = beforeCancel ? await beforeCancel() : true;
      if (ok !== false) finish(null);
    };
    head.append(h, button("×", "tr-x", tryCancel, "Close"));
    d.append(head, body, foot);
    d.addEventListener("cancel", (e) => {
      e.preventDefault();
      tryCancel();
    });
    d.addEventListener("close", () => finish(null));
    return {
      box: d, body, foot, heading: h, close: finish, cancel: tryCancel,
      onClose: (fn) => closers.push(fn),
      open(op) {
        opener = op || document.activeElement;
        document.body.appendChild(d);
        if (typeof d.showModal === "function") d.showModal();
        else d.setAttribute("open", "");
      },
    };
  }

  function confirmModal(text, okText, danger, opener) {
    return new Promise((resolve) => {
      const dlg = modal("Please confirm", "tr-confirm");
      dlg.body.appendChild(el("p", "", text));
      const ok = button(okText || "OK", danger ? "btn tr-danger" : "btn tr-primary",
                        () => dlg.close(true));
      dlg.foot.append(button("Cancel", "btn", () => dlg.close(false)), ok);
      dlg.onClose((r) => resolve(r === true));
      dlg.open(opener);
      ok.focus();
    });
  }

  // ------------------------------------------------------------ data

  function validStatuses(list) {
    if (!Array.isArray(list)) return null;
    const out = list.filter((s) => typeof s === "string" && s.trim()).map((s) => s.trim());
    return out.length ? Array.from(new Set(out)) : null;
  }

  function setApps(list) {
    apps = [];
    byId.clear();
    byJob.clear();
    for (const a of list) {
      if (!a || typeof a !== "object" || typeof a.id !== "string") continue;
      apps.push(a);
      byId.set(a.id, a);
      if (a.job_id) byJob.set(a.job_id, a);
    }
  }

  async function loadAll() {
    try {
      setupState = await api("GET", "/setup-state");
    } catch (e) {
      host.showMessage("The tracker did not answer: " + e.message);
      return;
    }
    needsSetup = Boolean(setupState && setupState.needs_setup);
    pagesAtLoad = pagesUrl(setupState && setupState.pages_url);
    syncLoadButton();
    if (needsSetup) {
      showSetupNotice();
      host.rerender();
      if (current.view === "applications") renderApps();
      if (current.view === "cvs") loadCvs();
      firstRunDialog();
      return;
    }
    await reloadApps();
    reloadAttention();
  }

  /** opts.keepPage: keep the rows shown so far in the jobs list. */
  async function reloadApps(opts) {
    try {
      const data = await api("GET", "/applications");
      statuses = validStatuses(data.statuses) || statuses;
      jobsLoaded = data.jobs_loaded !== false;
      setApps(Array.isArray(data.applications) ? data.applications : []);
      appsLoaded = true;
    } catch (e) {
      if (e.code === "setup_required") {
        needsSetup = true;
        showSetupNotice();
      }
      toastError(e);
    }
    buildStatusFilterOptions();
    const f = host.getFilters();
    if (f.tStatus && f.tStatus !== UNTRACKED && !statuses.includes(f.tStatus)) {
      host.updateFilters({tStatus: ""});      // a status that no longer exists
    } else {
      host.rerender({keepPage: Boolean(opts && opts.keepPage)});
    }
    updateNav();
    if (current.view === "applications") renderApps();
  }

  async function reloadAttention() {
    clearTimeout(attentionTimer);
    try {
      const data = await api("GET", "/attention");
      attention = Array.isArray(data.items) ? data.items : [];
      attentionError = "";
    } catch (e) {
      attentionError = e.message;
    }
    updateNav();
    if (current.view === "applications") renderAttention();
  }

  function scheduleAttention() {
    clearTimeout(attentionTimer);
    attentionTimer = setTimeout(reloadAttention, 300);
  }

  /** Puts a record from any API answer into the lists and updates the page. */
  function upsert(view) {
    if (!view || typeof view !== "object" || typeof view.id !== "string") return;
    const lean = Object.assign({}, view);
    delete lean.jd_markdown;
    delete lean.jd_text;
    delete lean.jd_html_saved;
    const old = byId.get(view.id);
    if (old && old.job_id && old.job_id !== lean.job_id) byJob.delete(old.job_id);
    byId.set(lean.id, lean);
    apps = old ? apps.map((a) => (a.id === lean.id ? lean : a)) : [lean].concat(apps);
    if (lean.job_id) byJob.set(lean.job_id, lean);
    if (detail && detail.id === view.id && view.jd_markdown !== undefined) detail = view;
    changed([old && old.job_id, lean.job_id], lean.id);
  }

  function removeApp(id) {
    const old = byId.get(id);
    if (!old) return;
    byId.delete(id);
    apps = apps.filter((a) => a.id !== id);
    if (old.job_id && byJob.get(old.job_id) === old) byJob.delete(old.job_id);
    if (detail && detail.id === id) detail = null;
    changed([old.job_id], null);
  }

  function changed(jobIds, appId) {
    const f = host.getFilters();
    if (f.tStatus || f.tHideApplied || f.tTrackedOnly) {
      // Rows may come or go: re-render, but keep the rows shown so far, the scroll
      // position and the focus on that row's status (if the row is still listed).
      const focused = jobIds.find((j) => j && rowCells.has(j) && rowCells.get(j).contains(document.activeElement));
      host.rerender({keepPage: true});
      const cell = focused ? rowCells.get(focused) : null;
      if (cell && cell.isConnected) cell.querySelector("select").focus();
    } else {
      for (const j of jobIds) if (j) refreshRow(j);
    }
    updateNav();
    if (current.view === "applications") renderApps();
    if (current.view === "app" && detail && appId && detail.id === appId) renderDetail();
    scheduleAttention();
  }

  // ------------------------------------------------------------ jobs view: status column

  const ext = {
    cell: (job) => statusCell(job),
    rowClass: (job) => (isApplied(byJob.get(job.id)) ? "is-applied" : ""),
    status: (id) => {
      const a = byJob.get(id);
      return a ? a.status : null;
    },
    applied: (id) => isApplied(byJob.get(id)),
    syncFilters: (f) => syncTrackerFilters(f),
  };

  function statusSelect(value, label, allowEmpty) {
    const sel = el("select", "tr-status");
    sel.setAttribute("aria-label", label);
    if (allowEmpty) sel.appendChild(option("", "—"));
    const list = statuses.slice();
    if (value && !list.includes(value)) list.push(value);
    for (const s of list) sel.appendChild(option(s, s));
    sel.value = value || "";
    if (value) sel.setAttribute("data-status", value);
    return sel;
  }

  function statusCell(job) {
    const app = byJob.get(job.id) || null;
    const wrap = el("div", "tr-cell");
    const sel = statusSelect(app ? app.status : "", "Tracker status: " + jobLabel(null, job), !app);
    sel.disabled = !appsLoaded || needsSetup || busy.has(job.id) || Boolean(app && busy.has(app.id));
    if (needsSetup) sel.title = "Set a data folder first";
    sel.addEventListener("change", () => {
      const next = sel.value;
      sel.value = app ? app.status : "";       // shown again once the change is saved
      if (next !== (app ? app.status : "")) requestStatus({job, app}, next, sel);
    });
    wrap.appendChild(sel);
    if (busy.has(job.id)) wrap.appendChild(el("span", "tr-busy muted", "Saving…"));
    if (app) {
      const open = el("a", "tr-open", "Details");
      open.href = HASH_PREFIX + "application/" + enc(app.id);
      open.setAttribute("aria-label", "Details: " + jobLabel(app));
      wrap.appendChild(open);
      if (app.jd && app.jd.missing) wrap.appendChild(jdMissing(app));
    }
    rowCells.set(job.id, wrap);
    return wrap;
  }

  /** "JD missing" with Fetch and Paste. */
  function jdMissing(app) {
    const box = el("div", "tr-jd-missing");
    box.appendChild(badge("JD missing", "tr-warn", "No job description saved for this application"));
    const label = jobLabel(app);
    if (app.job_id) {
      box.appendChild(button("Fetch", "btn-small", (e) => fetchJd(app, e.currentTarget),
                             "Fetch the job description: " + label));
    }
    box.appendChild(button("Paste", "btn-small", (e) => pasteJd(app, e.currentTarget),
                           "Paste the job description: " + label));
    return box;
  }

  function refreshRow(jobId) {
    const old = rowCells.get(jobId);
    if (!old || !old.isConnected) {
      rowCells.delete(jobId);
      return;
    }
    const job = host.jobById(jobId);
    if (!job) return;
    const hadFocus = old.contains(document.activeElement);
    const cell = statusCell(job);
    const tr = old.closest("tr");
    old.replaceWith(cell);
    if (tr) tr.classList.toggle("is-applied", isApplied(byJob.get(jobId)));
    if (hadFocus) cell.querySelector("select").focus();
  }

  // ------------------------------------------------------------ status changes

  /** target: {job, app}; the job row or the detail asked for status `next`. */
  async function requestStatus(target, next, opener) {
    const app = target.app || null;
    if (!next || needsSetup) return;
    if (next === "Applied") {
      openApplied({job: target.job || null, app, opener});
      return;
    }
    let extra = null;
    if (next === "Interview") {
      extra = await askInterview(app ? jobLabel(app) : jobLabel(null, target.job), opener);
      if (extra === null) return;
    }
    if (app) await postStatus(app, next, extra);
    else await createFromJob(target.job, next, extra);
  }

  async function createFromJob(job, status, extra) {
    if (!job || busy.has(job.id)) return;
    busy.add(job.id);
    refreshRow(job.id);
    try {
      const body = {job_id: job.id, job: jobSnapshot(job), status, fetch_jd: true};
      if (extra && extra.note) body.note = extra.note;
      // One call: the interview time goes on the record's first history entry.
      if (extra && extra.interview_at && status === "Interview") body.interview_at = extra.interview_at;
      const res = await api("POST", "/applications", body);
      const view = res.application;
      busy.delete(job.id);
      upsert(view);
      const jd = res.jd;
      if (jd && jd.ok === false) {
        toast(status + ": " + jobLabel(null, job) + ". The job description could not be fetched ("
          + str(jd.reason || "no reason given") + "). Use Fetch or Paste on the row.", "warn", true);
      } else {
        toast(status + ": " + jobLabel(null, job) + (jd && jd.ok ? ". Job description saved." : "."));
      }
    } catch (e) {
      busy.delete(job.id);
      refreshRow(job.id);
      toastError(e);
      if (e.code === "duplicate") reloadApps({keepPage: true});
    }
  }

  async function postStatus(app, status, extra) {
    if (busy.has(app.id)) return;
    busy.add(app.id);
    if (app.job_id) refreshRow(app.job_id);
    try {
      const body = {status};
      if (extra && extra.interview_at) body.interview_at = extra.interview_at;
      if (extra && extra.note) body.note = extra.note;
      const res = await api("POST", appPath(app.id, "/status"), body);
      busy.delete(app.id);
      upsert(res.application);
      toast(status + ": " + jobLabel(res.application) + ".");
    } catch (e) {
      busy.delete(app.id);
      if (app.job_id) refreshRow(app.job_id);
      if (current.view === "app") renderDetail();
      toastError(e);
    }
  }

  /** Interview date-time (optional) and note -> {interview_at, note} or null. */
  function askInterview(label, opener) {
    return new Promise((resolve) => {
      const dlg = modal("Interview: " + label, "tr-small");
      const when = input("datetime-local");
      when.step = 60;
      const note = input("text");
      note.maxLength = 2000;
      const err = el("p", "tr-error");
      err.setAttribute("role", "alert");
      err.hidden = true;
      dlg.body.append(
        field("Interview date and time (optional)", when, "tr-iv-when"),
        field("Note (optional)", note, "tr-iv-note"),
        err);
      let result = null;
      const ok = () => {
        const v = when.value ? interviewValue(when.value) : "";
        if (when.value && !v) {
          err.textContent = "Enter a date and time, or leave it empty.";
          err.hidden = false;
          return;
        }
        result = {interview_at: v, note: note.value.trim()};
        dlg.close("ok");
      };
      dlg.box.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && e.target && e.target.tagName === "INPUT") {
          e.preventDefault();
          ok();
        }
      });
      dlg.foot.append(button("Cancel", "btn", () => dlg.close(null)),
                      button("Set Interview", "btn tr-primary", ok));
      dlg.onClose(() => resolve(result));
      dlg.open(opener);
      when.focus();
    });
  }

  async function fetchJd(app, opener) {
    if (busy.has(app.id)) return;
    busy.add(app.id);
    if (opener) opener.disabled = true;
    try {
      const res = await api("POST", appPath(app.id, "/jd/fetch"), {});
      busy.delete(app.id);
      upsert(res.application);
      if (res.jd && res.jd.ok) toast("Job description saved: " + jobLabel(res.application) + ".");
      else {
        toast("Could not fetch the job description (" + str(res.jd && res.jd.reason) + ")."
          + " Paste it instead.", "warn", true);
      }
    } catch (e) {
      busy.delete(app.id);
      toastError(e);
    }
    if (opener && opener.isConnected) opener.disabled = false;
  }

  function pasteJd(app, opener) {
    const dlg = modal("Paste the job description: " + jobLabel(app), "tr-wide");
    const area = el("textarea", "tr-textarea");
    area.rows = 18;
    area.placeholder = "Paste the job description here";
    const err = el("p", "tr-error");
    err.setAttribute("role", "alert");
    err.hidden = true;
    dlg.body.append(field("Job description", area, "tr-paste-jd"), err);
    const save = async () => {
      if (!area.value.trim()) {
        err.textContent = "Paste the text first.";
        err.hidden = false;
        return;
      }
      saveBtn.disabled = true;
      try {
        const res = await api("PUT", appPath(app.id, "/jd"), {text: area.value});
        upsert(res.application);
        dlg.close("saved");
        toast("Job description saved.");
      } catch (e) {
        err.textContent = e.message;
        err.hidden = false;
        saveBtn.disabled = false;
      }
    };
    const saveBtn = button("Save", "btn tr-primary", save);
    dlg.box.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        save();
      }
    });
    dlg.foot.append(button("Cancel", "btn", () => dlg.close(null)), saveBtn);
    dlg.open(opener);
    area.focus();
  }

  // ------------------------------------------------------------ file picker (Applied panel, Add file)

  function hasFiles(e) {
    const types = e && e.dataTransfer ? Array.from(e.dataTransfer.types || []) : [];
    return types.includes("Files");
  }

  /** Drop zone + click to browse + a list of files with a type each.
   *  opts: {appId, wantCv, dropTarget, onChange}. The whole dropTarget lights
   *  up on dragover. */
  function filePicker(opts) {
    const files = [];
    const wrap = el("div", "tr-files");
    const zone = el("div", "tr-drop");
    const pick = input("file");
    pick.multiple = true;
    pick.accept = ACCEPT.join(",");
    pick.hidden = true;
    pick.tabIndex = -1;
    const choose = button("Choose files…", "btn", () => pick.click());
    zone.append(el("p", "tr-drop-text", opts.wantCv ? "Drop your CV here (and a cover letter, if any)"
      : "Drop files here"), choose,
                el("p", "muted tr-drop-hint", "PDF, Word (.docx, .doc), RTF, ODT, TXT or Markdown,"
                  + " up to 20 MB each. Your file is copied, never changed."));
    zone.addEventListener("click", (e) => {
      if (e.target === zone || (e.target.classList && e.target.classList.contains("tr-drop-text"))) {
        pick.click();
      }
    });
    pick.addEventListener("change", () => {
      add(pick.files);
      pick.value = "";
    });
    const errors = el("p", "tr-error");
    errors.setAttribute("role", "alert");
    errors.hidden = true;
    const list = el("ul", "tr-file-list");
    wrap.append(zone, errors, list, pick);

    const target = opts.dropTarget || zone;
    let depth = 0;
    target.addEventListener("dragenter", (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth++;
      target.classList.add("tr-drag");
    });
    target.addEventListener("dragover", (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
      target.classList.add("tr-drag");
    });
    target.addEventListener("dragleave", () => {
      depth = Math.max(0, depth - 1);
      if (!depth) target.classList.remove("tr-drag");
    });
    target.addEventListener("drop", (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth = 0;
      target.classList.remove("tr-drag");
      add(e.dataTransfer.files);
    });

    function add(fileList) {
      const msgs = [];
      for (const f of Array.from(fileList || [])) {
        const err = checkFile(f.name, f.size);
        if (err) {
          msgs.push(err);
          continue;
        }
        const hasCv = !opts.wantCv || files.some((x) => x.kind === "cv" && !x.invalid);
        const item = {file: f, kind: guessKind(f.name, hasCv), dup: null, checking: false,
                      invalid: "", done: false, row: el("li", "tr-file")};
        files.push(item);
        list.appendChild(item.row);
        renderItem(item);
        if (item.kind === "cv") check(item);
      }
      errors.textContent = msgs.join(" ");
      errors.hidden = !msgs.length;
      if (opts.onChange) opts.onChange();
    }

    function renderItem(item) {
      const li = item.row;
      li.textContent = "";
      li.classList.toggle("is-invalid", Boolean(item.invalid));
      const name = el("span", "tr-file-name", item.file.name);
      const size = el("span", "muted", fmtSize(item.file.size));
      const kind = el("select", "tr-kind");
      kind.setAttribute("aria-label", "Type of " + item.file.name);
      for (const [v, t] of KINDS) kind.appendChild(option(v, t));
      kind.value = item.kind;
      kind.disabled = item.done;
      kind.addEventListener("change", () => {
        item.kind = kind.value;
        item.dup = null;
        renderItem(item);
        if (item.kind === "cv") check(item);
      });
      const remove = button("Remove", "btn-small", () => {
        files.splice(files.indexOf(item), 1);
        li.remove();
      }, "Remove " + item.file.name);
      remove.disabled = item.done;
      li.append(name, " ", size, " ", kind, " ", remove);
      const note = el("p", "tr-file-note");
      note.setAttribute("role", "status");
      if (item.invalid) {
        note.classList.add("tr-error");
        note.textContent = item.invalid + " This file will not be saved.";
      } else if (item.checking) {
        note.textContent = "Checking whether you used this CV before…";
      } else if (item.dup && item.kind === "cv") {
        note.textContent = str(item.dup.message);
      } else if (item.done) {
        note.textContent = "Saved.";
      }
      if (note.textContent) li.appendChild(note);
    }

    async function check(item) {
      item.checking = true;
      renderItem(item);
      const fd = new FormData();
      fd.append("file", item.file, item.file.name);
      if (opts.appId) fd.append("app_id", opts.appId);
      try {
        const res = await api("POST", "/cv/check", fd);
        item.dup = res.duplicate || null;
      } catch (e) {
        if (e.status === 413 || e.status === 415) item.invalid = e.message;
        else item.dup = null;
      }
      item.checking = false;
      if (files.includes(item)) renderItem(item);
    }

    return {
      node: wrap, files,
      pending: () => files.filter((f) => !f.done && !f.invalid),
      setAppId: (id) => { opts.appId = id; },
      rerender: () => files.forEach(renderItem),
      add,
    };
  }

  /** Uploads every pending file; returns {notes, application}. Throws on the first failure. */
  async function uploadAll(appId, picker) {
    const notes = [];
    let last = null;
    for (const item of picker.pending()) {
      const fd = new FormData();
      fd.append("kind", item.kind);
      fd.append("file", item.file, item.file.name);
      const res = await api("POST", appPath(appId, "/files"), fd);
      item.done = true;
      last = res.application || last;
      if (res.cv_text && res.cv_text.note) notes.push(item.file.name + ": " + res.cv_text.note + ".");
      picker.rerender();
    }
    return {notes, application: last};
  }

  /** After a half-failed save: PATCH the fields and PUT the JD that changed since
   *  they were last sent (st.sentFields / st.sentJd are updated). */
  async function saveChanges(appId, st, fields, jd) {
    const patch = changedFields(st.sentFields, fields);
    if (patch) {
      const res = await api("PATCH", appPath(appId), patch);
      st.sentFields = Object.assign({}, st.sentFields || {}, patch);
      upsert(res.application);
    }
    if (jd && !sameJd(jd, st.sentJd)) {
      const res = await api("PUT", appPath(appId, "/jd"), jd);
      st.sentJd = jd;
      upsert(res.application);
    }
  }

  // ------------------------------------------------------------ Applied panel

  /** {job, app, opener}: job is the jobs.json row (null for closed postings),
   *  app the existing record (null for an untracked job). */
  function openApplied(params) {
    const job = params.job || null;
    const app = params.app || null;
    if (!job && !app) return;
    const label = app ? jobLabel(app) : jobLabel(null, job);
    const st = {jd: {mode: "loading"}, created: null, statusDone: false, saving: false, dirty: false,
                sentFields: null, sentJd: null};
    const dlg = modal("Applied: " + label, "tr-applied tr-wide", async () => {
      if (st.saving) return false;
      if (!st.dirty) return true;
      return confirmModal("Close without saving? The files and text you added are not saved.",
                          "Close without saving", true);
    });

    // job description
    const jdSec = el("section", "tr-section");
    jdSec.appendChild(el("h3", "", "Job description"));
    const jdBody = el("div", "tr-applied-jd");
    jdSec.appendChild(jdBody);
    let jdArea = null;

    function renderJd() {
      jdBody.textContent = "";
      jdArea = null;
      const j = st.jd;
      if (j.mode === "loading") {
        jdBody.appendChild(el("p", "muted", "Getting the job description…"));
        return;
      }
      const tools = el("div", "tr-tools");
      if (j.mode === "preview") {
        jdBody.appendChild(el("p", "muted", j.saved ? "Saved with this application"
          + (j.source ? " (from " + j.source + ")." : ".") : "Fetched from " + (j.source || "the job feed")
          + ". Check it; Save keeps it with the application."));
        const view = el("div", "tr-md tr-md-scroll");
        view.appendChild(renderMarkdown(j.markdown));
        view.tabIndex = 0;
        view.setAttribute("aria-label", "Job description");
        tools.append(button("Edit text", "btn-small", () => {
          st.jd = Object.assign({}, j, {mode: "edit"});
          renderJd();
          if (jdArea) jdArea.focus();
        }), button("Paste a different one", "btn-small", () => {
          st.jd = {mode: "paste", reason: "", markdown: j.markdown, saved: j.saved, original: j.original,
                   source: j.source};
          renderJd();
          if (jdArea) jdArea.focus();
        }));
        jdBody.append(tools, view);
      } else if (j.mode === "edit") {
        jdArea = el("textarea", "tr-textarea tr-mono");
        jdArea.rows = 16;
        jdArea.value = j.markdown;
        jdArea.addEventListener("input", () => {
          st.jd.markdown = jdArea.value;
          st.dirty = true;
        });
        tools.appendChild(button("Show preview", "btn-small", () => {
          st.jd = Object.assign({}, st.jd, {mode: "preview"});
          renderJd();
        }));
        jdBody.append(el("p", "muted", "Markdown; a backslash keeps the next character as it is."),
                      tools, field("Job description (Markdown)", jdArea, "tr-applied-jd-md"));
      } else {
        if (j.reason) jdBody.appendChild(el("p", "tr-warn-text", j.reason));
        if (j.markdown) {
          jdBody.appendChild(el("p", "muted", "Leave this empty to keep the fetched job description."));
        }
        jdArea = el("textarea", "tr-textarea");
        jdArea.rows = 12;
        jdArea.placeholder = "Paste the job description here (postings disappear, so keep a copy)";
        jdArea.value = j.pasted || "";
        jdArea.addEventListener("input", () => {
          st.jd.pasted = jdArea.value;
          st.dirty = true;
        });
        if (job || (app && app.job_id)) tools.appendChild(button("Try fetching again", "btn-small", loadJd));
        if (j.markdown) {
          tools.appendChild(button("Use the fetched text", "btn-small", () => {
            st.jd = {mode: "preview", markdown: j.markdown, original: j.original, saved: j.saved,
                     source: j.source};
            renderJd();
          }));
        }
        jdBody.append(tools, field("Job description", jdArea, "tr-applied-jd-paste"));
      }
    }

    async function loadJd() {
      st.jd = {mode: "loading"};
      renderJd();
      let next;
      try {
        const known = app ? byId.get(app.id) || app : null;
        if (known && known.jd && !known.jd.missing) {
          const full = await api("GET", appPath(known.id));
          next = full.jd_markdown
            ? {mode: "preview", markdown: full.jd_markdown, original: full.jd_markdown, saved: true,
               source: known.jd.fetched_from}
            : {mode: "paste", reason: "The saved job description file is missing; paste it again."};
        } else if (known && known.job_id) {
          const res = await api("POST", appPath(known.id, "/jd/fetch"), {});
          upsert(res.application);
          next = res.jd && res.jd.ok
            ? {mode: "preview", markdown: res.jd.markdown, original: res.jd.markdown, saved: true,
               source: res.jd.source}
            : {mode: "paste", reason: "Could not fetch it (" + str(res.jd && res.jd.reason)
               + "). Paste it below."};
        } else if (known) {
          next = {mode: "paste", reason: "Added by hand: paste the job description."};
        } else {
          const res = await api("POST", "/jd/preview", {job_id: job.id, job: jobSnapshot(job)});
          next = res.ok
            ? {mode: "preview", markdown: res.markdown, original: res.markdown, saved: false,
               source: res.source}
            : {mode: "paste", reason: "Could not fetch it (" + str(res.reason) + "). Paste it below."};
        }
      } catch (e) {
        next = {mode: "paste", reason: e.message};
      }
      st.jd = next;
      renderJd();
    }

    /** What to send as `jd`, or null (nothing new to save). */
    function jdPayload() {
      const j = st.jd;
      if (j.mode === "preview" || j.mode === "edit") {
        const md = str(j.markdown);
        if (!md.trim() || (j.saved && md === j.original)) return null;
        return {markdown: md};
      }
      if (j.mode === "paste") {
        if (str(j.pasted).trim()) return {text: j.pasted};
        // Left empty after "Paste a different one": keep the fetched text.
        const md = str(j.markdown);
        if (!md.trim() || (j.saved && md === j.original)) return null;
        return {markdown: md};
      }
      return null;
    }

    // files
    const filesSec = el("section", "tr-section");
    filesSec.appendChild(el("h3", "", "CV and other files"));
    const picker = filePicker({appId: app ? app.id : null, wantCv: !(app && app.cv), dropTarget: dlg.box,
                               onChange: () => { st.dirty = true; }});
    filesSec.appendChild(picker.node);
    if (app && app.cv) filesSec.appendChild(el("p", "muted", "Already saved: " + cvName(app) + "."));

    // fields
    const fieldsSec = el("section", "tr-section tr-fields");
    const dateApplied = input("date", (app && app.date_applied) || today());
    dateApplied.required = true;
    const followUp = input("date", (app && app.follow_up) || "");
    const contact = input("text", (app && app.contact) || "");
    contact.maxLength = 2000;
    const notes = el("textarea", "tr-textarea");
    notes.rows = 3;
    notes.value = (app && app.notes) || "";
    for (const c of [dateApplied, followUp, contact, notes]) {
      c.addEventListener("input", () => { st.dirty = true; });
    }
    fieldsSec.append(
      field("Date applied", dateApplied, "tr-ap-date"),
      field("Follow up on (optional)", followUp, "tr-ap-follow"),
      field("Contact (optional)", contact, "tr-ap-contact", "tr-grow"),
      field("Notes", notes, "tr-ap-notes", "tr-full"));

    const statusLine = el("p", "tr-status-line");
    statusLine.setAttribute("role", "status");
    const say = (text, isError) => {
      statusLine.textContent = text;
      statusLine.classList.toggle("tr-error", Boolean(isError));
    };
    const saveBtn = button("Save", "btn tr-primary", () => save());
    saveBtn.title = "Ctrl+Enter (Cmd+Enter on a Mac)";
    dlg.body.append(jdSec, filesSec, fieldsSec);
    dlg.foot.append(statusLine, button("Cancel", "btn", () => dlg.cancel()), saveBtn);
    dlg.box.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        save();
      }
    });

    async function save() {
      if (st.saving) return;
      const dApplied = dateApplied.value || today();
      if (!realDay(dApplied) || (followUp.value && !realDay(followUp.value))) {
        say("Dates must be real days (YYYY-MM-DD).", true);
        return;
      }
      if (st.jd.mode === "loading") {
        say("Still getting the job description; one moment.", true);
        return;
      }
      st.saving = true;
      saveBtn.disabled = true;
      say("Saving…");
      const fields = {date_applied: dApplied, follow_up: followUp.value || null,
                      contact: contact.value, notes: notes.value};
      try {
        let appId = app ? app.id : st.created;
        const jd = jdPayload();
        if (!st.statusDone) {
          let res;
          if (!appId) {
            const body = {job_id: job.id, job: jobSnapshot(job), status: "Applied", fetch_jd: false,
                          fields};
            if (jd) body.jd = jd;
            res = await api("POST", "/applications", body);
            appId = st.created = res.application.id;
          } else {
            const body = {status: "Applied", fields};
            if (jd) body.jd = jd;
            res = await api("POST", appPath(appId, "/status"), body);
          }
          st.statusDone = true;
          st.sentFields = fields;
          st.sentJd = jd;
          picker.setAppId(appId);
          upsert(res.application);
        } else {
          // Save again after a half-failed save: the record exists; send what changed since.
          await saveChanges(appId, st, fields, jd);
        }
        const up = await uploadAll(appId, picker);
        if (up.application) upsert(up.application);
        st.dirty = false;
        st.saving = false;
        dlg.close("saved");
        const saved = picker.files.filter((f) => f.done).length;
        toast("Applied: " + label + (saved ? " (" + plural(saved, "file")
          + " saved)." : "."));
        for (const note of up.notes) toast(note, "warn", true);
      } catch (e) {
        say(e.message + (st.statusDone ? " The application itself is saved; Save again to retry"
          + " the rest." : ""), true);
        if (e.code === "duplicate") reloadApps({keepPage: true});
      } finally {
        st.saving = false;
        saveBtn.disabled = false;
      }
    }

    dlg.open(params.opener);
    loadJd();
    dateApplied.focus();
  }

  // ------------------------------------------------------------ tracker filters (jobs view)

  function buildTrackerFilters() {
    const marks = $("f-marks");
    if (!marks || !marks.parentNode) return;
    const fs = el("fieldset", "checks tr-filters");
    fs.id = "tr-filters";
    fs.appendChild(el("legend", "", "Tracker"));
    const hide = input("checkbox");
    const tracked = input("checkbox");
    const hideLabel = el("label");
    hide.id = "tr-f-hide-applied";
    hideLabel.append(hide, " Hide jobs I've applied to");
    const trackedLabel = el("label");
    tracked.id = "tr-f-tracked";
    trackedLabel.append(tracked, " Only tracked jobs");
    const sel = el("select", "tr-f-status");
    sel.id = "tr-f-status";
    const selLabel = el("label", "tr-f-status-label", "Status");
    selLabel.htmlFor = sel.id;
    const selWrap = el("span", "tr-f-status-wrap");
    selWrap.append(selLabel, sel);
    fs.append(hideLabel, trackedLabel, selWrap);
    marks.parentNode.insertBefore(fs, marks.nextSibling);
    ui.fHide = hide;
    ui.fTracked = tracked;
    ui.fStatus = sel;
    hide.addEventListener("change", () => host.updateFilters({tHideApplied: hide.checked}));
    tracked.addEventListener("change", () => host.updateFilters({tTrackedOnly: tracked.checked}));
    sel.addEventListener("change", () => host.updateFilters({tStatus: sel.value}));
    buildStatusFilterOptions();
  }

  function buildStatusFilterOptions() {
    const sel = ui.fStatus;
    if (!sel) return;
    sel.textContent = "";
    sel.append(option("", "Any"), option(UNTRACKED, "Not tracked"));
    for (const s of statuses) sel.appendChild(option(s, s));
    syncTrackerFilters(host.getFilters());
  }

  function syncTrackerFilters(f) {
    if (!ui.fStatus) return;
    ui.fHide.checked = Boolean(f.tHideApplied);
    ui.fTracked.checked = Boolean(f.tTrackedOnly);
    ui.fStatus.value = f.tStatus || "";
  }

  // ------------------------------------------------------------ chrome: nav, views, quit

  /** Adds a view to the tracker's nav (T5: CVs, Settings). show(id) renders it. */
  function addView(name, labelText, section, show) {
    const b = button(labelText, "tr-nav-btn", () => navigate(name));
    b.setAttribute("data-view", name);
    const count = el("span", "tr-nav-count");
    b.appendChild(count);
    ui.navViews.appendChild(b);
    if (section && !section.parentNode) ui.main.appendChild(section);
    if (section) section.hidden = true;
    views.set(name, {button: b, count, section, show: show || (() => {})});
    return views.get(name);
  }

  function buildChrome() {
    ui.main = $("main");
    ui.tablist = document.querySelector('[role="tablist"]');
    ui.results = $("results-panel");

    const nav = el("nav", "tr-nav");
    nav.setAttribute("aria-label", "Tracker");
    ui.navViews = el("div", "tr-nav-views");
    const right = el("div", "tr-nav-right");
    right.append(el("span", "tr-nav-mode muted", "Tracker mode · only on this computer"),
                 button("Quit", "btn-small tr-quit", quit, "Quit the tracker"));
    nav.append(ui.navViews, right);
    ui.banner = el("div", "message tr-banner");
    ui.banner.setAttribute("role", "alert");
    ui.banner.hidden = true;
    ui.setup = el("div", "message tr-setup");
    ui.setup.hidden = true;
    ui.main.insertBefore(ui.setup, ui.main.firstChild);
    ui.main.insertBefore(ui.banner, ui.main.firstChild);
    ui.main.insertBefore(nav, ui.main.firstChild);

    const jobsBtn = button("Jobs", "tr-nav-btn", () => navigate("jobs"));
    jobsBtn.setAttribute("data-view", "jobs");
    ui.navViews.appendChild(jobsBtn);
    views.set("jobs", {button: jobsBtn, count: null, section: null, show: () => {}});

    addView("applications", "My applications", buildAppsView(), () => renderApps());
    addView("cvs", "CVs", buildCvsView(), () => loadCvs());
    addView("settings", "Settings", buildSettingsView(), () => loadSettings());
    ui.detail = el("section", "panel tr-view tr-detail");
    ui.detail.id = "tr-detail";
    ui.detail.setAttribute("aria-label", "Application");
    ui.detail.hidden = true;
    ui.main.appendChild(ui.detail);
    views.set("app", {button: null, count: null, section: ui.detail, show: (id) => loadDetail(id)});

    buildTrackerFilters();
    ui.toasts = el("div", "tr-toasts");
    ui.toasts.setAttribute("aria-live", "polite");
    document.body.appendChild(ui.toasts);
  }

  function updateNav() {
    const v = views.get("applications");
    if (v && v.count) {
      const n = attention.length;
      v.count.textContent = appsLoaded ? " (" + apps.length + ")" : "";
      v.button.classList.toggle("has-attention", n > 0);
      v.button.title = n ? n + (n === 1 ? " item needs" : " items need") + " attention" : "";
    }
  }

  function navigate(name, id) {
    const hash = name === "app" ? HASH_PREFIX + "application/" + enc(id) : HASH_PREFIX + name;
    if (window.location.hash !== hash) {
      try {
        window.history.pushState(null, "", hash);
      } catch (e) {
        window.location.hash = hash;
      }
    }
    showView(name, id || null, true);
  }

  /** The view for a location hash; other hashes (#sources, #main) keep the view (null). */
  function routeOf(hash, known) {
    const h = str(hash);
    if (h === "" || h === "#") return {view: "jobs", id: null};
    if (!h.startsWith(HASH_PREFIX)) return null;
    let rest = h.slice(HASH_PREFIX.length);
    try {
      rest = decodeURIComponent(rest);
    } catch (e) {
      return {view: "jobs", id: null};
    }
    if (rest.startsWith("application/") && rest.length > 12) return {view: "app", id: rest.slice(12)};
    const names = known || Array.from(views.keys());
    if (rest !== "app" && names.includes(rest)) return {view: rest, id: null};
    return {view: "jobs", id: null};
  }

  function route() {
    const r = routeOf(window.location.hash);
    if (r && (r.view !== current.view || r.id !== current.id)) showView(r.view, r.id, true);
  }

  function showView(name, id, focus) {
    if (!views.has(name)) name = "jobs";
    const changedView = current.view !== name || current.id !== id;
    current = {view: name, id};
    const onJobs = name === "jobs";
    if (ui.tablist) ui.tablist.hidden = !onJobs;
    if (ui.results) ui.results.hidden = !onJobs;
    for (const [key, v] of views) {
      if (v.section) v.section.hidden = key !== name;
      if (v.button) {
        const on = key === name || (name === "app" && key === "applications");
        if (on) v.button.setAttribute("aria-current", "page");
        else v.button.removeAttribute("aria-current");
      }
    }
    if (name !== "app") {
      releaseBlobs();
      detail = null;
    }
    // The detail's heading is built when its data arrives: renderDetail focuses it then.
    focusDetailHeading = Boolean(focus && changedView && name === "app");
    views.get(name).show(id);
    if (focus && changedView && name !== "app") focusHeading(name);
  }

  function focusHeading(name) {
    const v = views.get(name);
    const target = name === "jobs" ? $("results-heading") : v && v.section && v.section.querySelector("h2");
    if (!target) return;
    if (!target.hasAttribute("tabindex")) target.tabIndex = -1;
    target.focus();
  }

  async function quit(e) {
    const opener = e && e.currentTarget;
    const ok = await confirmModal("Stop the tracker? This page stops working until you start it"
      + " again.", "Stop the tracker", true, opener);
    if (!ok) return;
    try {
      await api("POST", "/quit");
    } catch (err) {
      if (err.status !== 0) {
        toastError(err);
        return;
      }
    }
    showStopped();
  }

  function showStopped() {
    releaseBlobs();
    stopped = true;
    clearTimeout(attentionTimer);
    clearTimeout(searchTimer);
    document.body.textContent = "";
    const box = el("main", "tr-stopped");
    box.append(el("h1", "", "Tracker stopped"),
               el("p", "", "Tracker stopped, you can close this tab."),
               el("p", "muted", "Start it again with python -m apptracker (or the launcher)."));
    document.body.appendChild(box);
    document.title = "Tracker stopped";
  }

  function showSetupNotice() {
    const s = setupState || {};
    ui.setup.hidden = false;
    ui.setup.textContent = "";
    if (s.setup_error) {
      ui.setup.append(el("strong", "", "The data folder can't be used, so the tracker can't save anything. "),
                      button("Fix the data folder", "btn-small", (e) => firstRunDialog(e.currentTarget)));
    } else {
      ui.setup.append(el("strong", "", "The tracker has no data folder yet, so it can't save anything. "),
                      button("Set up the tracker", "btn-small", (e) => firstRunDialog(e.currentTarget)));
    }
    if (s.setup_error) ui.setup.appendChild(el("p", "", "Problem: " + s.setup_error));
  }

  // ------------------------------------------------------------ My applications

  const APP_COLUMNS = [["date", "Applied"], ["company", "Company"], ["title", "Title"],
                       ["status", "Status"], ["cv", "CV used"], ["follow_up", "Follow-up"]];

  function buildAppsView() {
    const sec = el("section", "panel tr-view tr-apps");
    sec.id = "tr-apps";
    sec.hidden = true;
    sec.setAttribute("aria-labelledby", "tr-apps-h");
    const h = el("h2", "tr-view-title", "My applications");
    h.id = "tr-apps-h";
    h.tabIndex = -1;
    ui.appsNotice = el("p", "tr-warn-text");
    ui.appsNotice.hidden = true;
    ui.summary = el("div", "tr-summary");
    ui.summary.setAttribute("role", "group");
    ui.summary.setAttribute("aria-label", "Applications per status");

    const att = el("section", "tr-attention");
    att.setAttribute("aria-labelledby", "tr-att-h");
    ui.attentionTitle = el("h3", "", "Needs attention");
    ui.attentionTitle.id = "tr-att-h";
    ui.attentionBody = el("div", "tr-att-body");
    att.append(ui.attentionTitle, ui.attentionBody);

    const form = el("form", "filters tr-apps-filters");
    form.setAttribute("role", "search");
    form.setAttribute("aria-label", "Filter applications");
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      clearTimeout(searchTimer);
      runSearch();
    });
    const q = input("search");
    q.placeholder = "Company, title, notes or job description";
    q.autocomplete = "off";
    q.spellcheck = false;
    q.addEventListener("input", () => {
      appsQuery.q = q.value;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(runSearch, SEARCH_DEBOUNCE_MS);
    });
    const st = el("select");
    st.addEventListener("change", () => {
      appsQuery.status = st.value;
      renderApps();
    });
    const from = input("date");
    const to = input("date");
    from.addEventListener("change", () => {
      appsQuery.from = from.value;
      renderApps();
    });
    to.addEventListener("change", () => {
      appsQuery.to = to.value;
      renderApps();
    });
    const clear = button("Clear", "btn", () => {
      q.value = "";
      from.value = "";
      to.value = "";
      appsQuery.q = "";
      appsQuery.from = "";
      appsQuery.to = "";
      appsQuery.status = "";
      search = null;
      renderApps();
    });
    const row = el("div", "filter-row");
    row.append(field("Search applications", q, "tr-q", "field-search"),
               field("Status", st, "tr-q-status"),
               field("From (applied, or saved)", from, "tr-q-from"),
               field("To", to, "tr-q-to"), clear);
    form.appendChild(row);
    ui.q = q;
    ui.qStatus = st;

    ui.appsCount = el("p", "result-count");
    ui.appsCount.setAttribute("role", "status");
    ui.appsCount.setAttribute("aria-live", "polite");
    const wrap = el("div", "table-wrap");
    const table = el("table", "jobs tr-apps-table");
    const cap = el("caption", "sr-only", "Tracked applications");
    const thead = el("thead");
    const tr = el("tr");
    ui.sortHeads = [];
    for (const [key, text] of APP_COLUMNS) {
      const th = el("th", "tr-c-" + key);
      th.scope = "col";
      const b = button(text, "sort-btn tr-sort", () => {
        if (appsSort.key === key) appsSort.dir = appsSort.dir === "asc" ? "desc" : "asc";
        else {
          appsSort.key = key;
          appsSort.dir = key === "date" || key === "follow_up" ? "desc" : "asc";
        }
        renderApps();
      });
      th.appendChild(b);
      tr.appendChild(th);
      ui.sortHeads.push([key, th]);
    }
    thead.appendChild(tr);
    ui.appsBody = el("tbody");
    table.append(cap, thead, ui.appsBody);
    wrap.appendChild(table);
    ui.appsTable = table;
    ui.appsEmpty = el("div", "empty");
    ui.appsEmpty.hidden = true;
    const tools = el("div", "tr-tools tr-apps-tools");
    tools.appendChild(button("Add manually…", "btn", (e) => addManualDialog(e.currentTarget),
                             "Add an application by hand (a job that is not in the list)"));
    sec.append(h, tools, ui.appsNotice, ui.summary, att, form, ui.appsCount, wrap, ui.appsEmpty);
    return sec;
  }

  async function runSearch() {
    const q = appsQuery.q.trim();
    if (!q) {
      search = null;
      renderApps();
      return;
    }
    const seq = ++searchSeq;
    ui.appsCount.textContent = "Searching…";
    try {
      const res = await api("GET", "/search?q=" + enc(q) + "&limit=500");
      if (seq !== searchSeq) return;
      const hits = new Map();
      for (const r of Array.isArray(res.results) ? res.results : []) if (r && r.id) hits.set(r.id, r);
      search = {q, hits, terms: searchTerms(q)};
    } catch (e) {
      if (seq !== searchSeq) return;
      search = null;
      toastError(e);
    }
    renderApps();
  }

  function renderSummary() {
    ui.summary.textContent = "";
    const all = button("All " + apps.length, "tr-sum", () => {
      appsQuery.status = "";
      renderApps();
    });
    all.setAttribute("aria-pressed", String(!appsQuery.status));
    ui.summary.appendChild(all);
    for (const {status, count} of statusCounts(apps, statuses)) {
      const b = button("", "tr-sum", () => {
        appsQuery.status = appsQuery.status === status ? "" : status;
        renderApps();
      });
      b.append(chip(status), " " + count);
      b.setAttribute("aria-pressed", String(appsQuery.status === status));
      b.setAttribute("aria-label", status + ": " + count);
      ui.summary.appendChild(b);
    }
  }

  function attentionAction(it, action) {
    const label = str(it.title) + " at " + str(it.company);
    if (action === "mark_no_response") {
      return button("Mark No response", "btn-small", (e) => {
        const app = byId.get(it.id);
        if (!app) return;
        e.currentTarget.disabled = true;
        postStatus(app, "No response");
      }, "Mark No response: " + label);
    }
    if (action === "snooze") {
      return button("Snooze " + SNOOZE_DAYS + " days", "btn-small", async (e) => {
        const b = e.currentTarget;
        b.disabled = true;
        try {
          const res = await api("POST", appPath(it.id, "/snooze"), {days: SNOOZE_DAYS});
          upsert(res.application);
          reloadAttention();
          toast("Snoozed for " + SNOOZE_DAYS + " days: " + label + ".");
        } catch (err) {
          if (b.isConnected) b.disabled = false;
          toastError(err);
        }
      }, "Snooze " + SNOOZE_DAYS + " days: " + label);
    }
    return null;
  }

  function renderAttention() {
    const body = ui.attentionBody;
    body.textContent = "";
    ui.attentionTitle.textContent = "Needs attention" + (attention.length ? " (" + attention.length + ")" : "");
    if (attentionError) {
      body.appendChild(el("p", "tr-error", "Could not load: " + attentionError));
      return;
    }
    const groups = attentionGroups(attention);
    if (!groups.length) {
      body.appendChild(el("p", "muted", "Nothing needs attention right now."));
      return;
    }
    for (const g of groups) {
      const box = el("div", "tr-att-group tr-att-" + g.kind);
      box.appendChild(el("h4", "", g.title));
      const ul = el("ul", "tr-att-list");
      for (const it of g.items) {
        const li = el("li", "tr-att-item");
        const link = el("a", "tr-att-link");
        link.href = HASH_PREFIX + "application/" + enc(it.id);
        link.append(el("span", "tr-att-company", str(it.company)), " · ", str(it.title));
        li.append(link, " ", el("span", "tr-att-msg", str(it.message)));
        const acts = el("span", "tr-att-actions");
        for (const a of Array.isArray(it.actions) ? it.actions : []) {
          const b = attentionAction(it, a);
          if (b) acts.appendChild(b);
        }
        if (acts.children.length) li.appendChild(acts);
        ul.appendChild(li);
      }
      box.appendChild(ul);
      body.appendChild(box);
    }
  }

  function appRow(a, terms, hit) {
    const snap = snapOf(a);
    const tr = el("tr", "tr-app");
    const now = today();
    const date = el("td", "tr-c-date");
    if (a.date_applied) {
      const t = el("time", "", fmtDay(a.date_applied, now));
      t.setAttribute("datetime", a.date_applied);
      date.appendChild(t);
    } else {
      date.appendChild(el("span", "muted", "—"));
      date.title = "Not applied yet" + (a.created_at ? "; saved " + str(a.created_at).slice(0, 10) : "");
    }
    const company = appendHighlighted(el("td", "tr-c-company"), snap.company || "?", terms);
    const title = el("td", "tr-c-title");
    const link = el("a", "job-title tr-app-link");
    link.href = HASH_PREFIX + "application/" + enc(a.id);
    appendHighlighted(link, snap.title || "(untitled)", terms);
    title.appendChild(link);
    if (a.posting_closed) {
      title.append(" ", badge("Posting closed", "tr-closed",
                              a.posting_closed_on ? "Closed on " + a.posting_closed_on : "No longer listed"));
    }
    if (a.posting_closed && Array.isArray(a.repost) && a.repost.length) {
      title.append(" ", badge("Possible repost", "tr-repost-badge", "A similar job is listed again"));
    }
    if (a.jd && a.jd.missing) title.append(" ", badge("JD missing", "tr-warn"));
    if (hit && Array.isArray(hit.snippets)) {
      const snips = el("div", "tr-snippets");
      for (const s of hit.snippets) {
        if (!s || !has(SEARCH_FIELDS, s.field) || s.field === "company" || s.field === "title") continue;
        const p = el("p", "tr-snippet");
        p.appendChild(el("span", "tr-snippet-field", SEARCH_FIELDS[s.field] + ": "));
        appendParts(p, s.parts);
        snips.appendChild(p);
      }
      if (snips.children.length) title.appendChild(snips);
    }
    const status = el("td", "tr-c-status");
    status.appendChild(chip(a.status));
    const cv = el("td", "tr-c-cv", cvName(a) || "—");
    const fu = el("td", "tr-c-follow");
    if (a.follow_up) {
      const t = el("time", "", fmtDay(a.follow_up, now));
      t.setAttribute("datetime", a.follow_up);
      fu.appendChild(t);
      if (a.follow_up <= now && !CLOSED_STATUSES.includes(a.status)) {
        fu.classList.add("tr-due");
        fu.title = "Follow-up due";
      }
    }
    tr.append(date, company, title, status, cv, fu);
    return tr;
  }

  function renderApps() {
    if (!ui.appsBody) return;
    renderSummary();
    renderAttention();
    // status options from the same list the server sent, plus any status in use
    const keep = appsQuery.status;
    ui.qStatus.textContent = "";
    ui.qStatus.appendChild(option("", "Any status"));
    const list = statuses.slice();
    for (const a of apps) if (!list.includes(a.status)) list.push(a.status);
    for (const s of list) ui.qStatus.appendChild(option(s, s));
    appsQuery.status = list.includes(keep) ? keep : "";
    ui.qStatus.value = appsQuery.status;
    ui.appsNotice.hidden = jobsLoaded;
    ui.appsNotice.textContent = jobsLoaded ? "" : "The job list (jobs.json) could not be read, so"
      + " \"Posting closed\" can't be checked right now.";

    const q = appsQuery.q.trim();
    let rows = filterApps(apps, appsQuery);
    const searching = Boolean(q && search);
    if (searching) rows = rows.filter((a) => search.hits.has(a.id));
    rows = sortApps(rows, appsSort.key, appsSort.dir, statuses);
    const terms = searching ? search.terms : [];
    ui.appsBody.textContent = "";
    const frag = document.createDocumentFragment();
    for (const a of rows) frag.appendChild(appRow(a, terms, searching ? search.hits.get(a.id) : null));
    ui.appsBody.appendChild(frag);
    for (const [key, th] of ui.sortHeads) {
      th.setAttribute("aria-sort", key !== appsSort.key ? "none"
        : appsSort.dir === "asc" ? "ascending" : "descending");
    }
    ui.appsTable.hidden = rows.length === 0;
    ui.appsEmpty.hidden = rows.length !== 0;
    ui.appsEmpty.textContent = "";
    if (!appsLoaded) {
      ui.appsCount.textContent = needsSetup ? "No data folder yet." : "Loading…";
    } else if (!apps.length) {
      ui.appsCount.textContent = "No applications yet.";
      ui.appsEmpty.appendChild(el("p", "", "Choose a status on any job in the Jobs view to start"
        + " tracking it."));
    } else {
      ui.appsCount.textContent = (rows.length === apps.length ? plural(apps.length, "application")
        : rows.length + " of " + plural(apps.length, "application"))
        + (q && !search ? " · searching…" : "");
      if (!rows.length) ui.appsEmpty.appendChild(el("p", "", "No applications match."));
    }
  }

  // ------------------------------------------------------------ application detail

  async function loadDetail(id) {
    const seq = ++detailSeq;
    if (!detail || detail.id !== id) {
      releaseBlobs();
      detail = null;
      ui.detail.textContent = "";
      ui.detail.appendChild(el("p", "muted", "Loading…"));
    }
    try {
      const full = await api("GET", appPath(id));
      if (seq !== detailSeq || current.view !== "app" || current.id !== id) return;
      detail = full;
      // The highlight follows the current search text (none when the box is empty).
      jdTerms = appsQuery.q.trim() ? searchTerms(appsQuery.q) : null;
      upsert(full);
      if (current.view === "app" && detail && detail.id === id) renderDetail();
    } catch (e) {
      if (seq !== detailSeq) return;
      ui.detail.textContent = "";
      const back = backButton();
      ui.detail.append(back, el("p", "tr-error", e.message));
      if (focusDetailHeading) {
        focusDetailHeading = false;
        back.focus();
      }
    }
  }

  function backButton() {
    return button("← My applications", "btn-small tr-back", () => navigate("applications"));
  }

  function renderDetail() {
    const a = detail;
    if (!a) return;
    const root = ui.detail;
    const active = document.activeElement;
    const focusId = active && root.contains(active) ? active.id : "";
    root.textContent = "";
    const snap = snapOf(a);
    const job = a.job_id ? host.jobById(a.job_id) : null;
    const now = today();

    const head = el("header", "tr-detail-head");
    head.appendChild(backButton());
    head.appendChild(el("p", "tr-detail-company", str(snap.company)));
    const h = el("h2", "tr-view-title", str(snap.title) || "(untitled)");
    h.id = "tr-detail-h";
    h.tabIndex = -1;
    head.appendChild(h);
    if (a.posting_closed) {
      h.append(" ", badge("Posting closed", "tr-closed",
                          a.posting_closed_on ? "Closed on " + a.posting_closed_on : ""));
    }

    const meta = el("div", "tr-detail-meta");
    const sel = statusSelect(a.status, "Status of this application", false);
    sel.id = "tr-detail-status";
    sel.disabled = busy.has(a.id);
    sel.addEventListener("change", () => {
      const next = sel.value;
      sel.value = a.status;
      if (next !== a.status) requestStatus({job, app: byId.get(a.id) || a}, next, sel);
    });
    const stWrap = el("span", "tr-meta-item");
    const stLabel = el("label", "", "Status ");
    stLabel.htmlFor = sel.id;
    stWrap.append(stLabel, sel);
    meta.appendChild(stWrap);
    const item = (label, value) => {
      if (!value) return;
      const s = el("span", "tr-meta-item");
      s.append(el("span", "muted", label + " "), value);
      meta.appendChild(s);
    };
    item("Applied", a.date_applied ? fmtDay(a.date_applied, now) : "");
    item("Saved", a.created_at ? fmtDay(str(a.created_at).slice(0, 10), now) : "");
    item("Follow up", a.follow_up ? fmtDay(a.follow_up, now) : "");
    item("Location", str(snap.location));
    item("Closed", a.posting_closed_on ? fmtDay(a.posting_closed_on, now) : "");
    const url = safeHref(snap.url);
    if (url) {
      const link = el("a", "tr-posting", "Open the posting");
      link.href = url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.appendChild(el("span", "sr-only", " (opens in a new tab)"));
      meta.appendChild(link);
    }
    head.appendChild(meta);

    const actions = el("div", "tr-actions");
    const cvFile = a.cv ? a.cv.file : null;
    const openCv = button("Open CV", "btn", (e) => openFile(a, cvFile, e.currentTarget));
    openCv.disabled = !cvFile;
    if (!cvFile) openCv.title = "No CV saved yet";
    actions.append(
      button("Edit", "btn", (e) => editDialog(a, e.currentTarget)),
      button("Open folder", "btn", (e) => simplePost(appPath(a.id, "/open-folder"),
                                                       "Opened the folder.", e.currentTarget)),
      openCv,
      button("Add file", "btn", (e) => addFileDialog(a, e.currentTarget)),
      button("Delete", "btn tr-danger", (e) => deleteApp(a, e.currentTarget)));
    head.appendChild(actions);
    root.appendChild(head);

    const repost = repostHint(a);
    if (repost) root.appendChild(repost);

    const grid = el("div", "tr-detail-grid");
    grid.append(jdPanel(a), filesPanel(a));
    root.appendChild(grid);

    const notes = el("section", "tr-section tr-notes");
    notes.appendChild(el("h3", "", "Notes"));
    if (a.contact) {
      const c = el("p", "tr-contact");
      c.append(el("span", "muted", "Contact: "), str(a.contact));
      notes.appendChild(c);
    }
    notes.appendChild(a.notes ? el("p", "tr-pre", str(a.notes)) : el("p", "muted", "No notes."));
    root.appendChild(notes);
    root.appendChild(timeline(a));
    if (focusDetailHeading) {
      focusDetailHeading = false;
      h.focus();
    } else if (focusId) {
      const again = $(focusId);
      if (again) again.focus();
    }
  }

  function repostHint(a) {
    if (!a.posting_closed || !Array.isArray(a.repost) || !a.repost.length) return null;
    const box = el("section", "tr-repost");
    box.setAttribute("aria-label", "Possible repost");
    box.appendChild(el("p", "", "Possible repost: this posting closed, and " + str(snapOf(a).company)
      + " now lists a similar job. Link it only if it is the same job."));
    const ul = el("ul");
    for (const r of a.repost) {
      if (!r || !r.job_id) continue;
      const li = el("li");
      const url = safeHref(r.url);
      const t = el(url ? "a" : "span", "tr-repost-title", str(r.title) || "(untitled)");
      if (url) {
        t.href = url;
        t.target = "_blank";
        t.rel = "noopener noreferrer";
      }
      li.appendChild(t);
      const bits = [str(r.location), r.posted ? "posted " + fmtDay(r.posted, today()) : ""]
        .filter(Boolean);
      if (bits.length) li.append(" · " + bits.join(" · "));
      li.append(" ", button("Link to the new posting", "btn-small",
                            (e) => linkRepost(a, r, e.currentTarget),
                            "Link to the new posting: " + str(r.title)));
      ul.appendChild(li);
    }
    box.appendChild(ul);
    return box;
  }

  async function linkRepost(a, r, opener) {
    const ok = await confirmModal("Link this application to the new posting \"" + str(r.title)
      + "\"? Its history and files stay; the old posting is noted in the history.",
                                  "Link to the new posting", false, opener);
    if (!ok) return;
    try {
      const res = await api("POST", appPath(a.id, "/link-job"), {job_id: r.job_id});
      upsert(res.application);
      toast("Linked to the new posting.");
    } catch (e) {
      toastError(e);
    }
  }

  function jdPanel(a) {
    const sec = el("section", "tr-section tr-jd");
    sec.appendChild(el("h3", "", "Job description"));
    if (!a.jd_markdown) {
      sec.appendChild(el("p", "muted", "No job description saved."));
      sec.appendChild(jdMissing(a));
      return sec;
    }
    const info = a.jd || {};
    const src = info.fetched_from === "pasted" ? "Pasted"
      : info.fetched_from ? "Fetched from " + info.fetched_from : "Saved";
    const when = info.fetched_at ? " on " + fmtDay(str(info.fetched_at).slice(0, 10), today()) : "";
    sec.appendChild(el("p", "muted tr-jd-meta", src + when + (info.edited ? ", edited." : ".")));
    const tools = el("div", "tr-tools");
    const hl = input("search", jdTerms ? jdTerms.join(" ") : "");
    hl.placeholder = "Words to highlight";
    const view = el("div", "tr-md");
    view.appendChild(renderMarkdown(a.jd_markdown, jdTerms || []));
    hl.addEventListener("input", () => {
      jdTerms = searchTerms(hl.value);
      view.textContent = "";
      view.appendChild(renderMarkdown(a.jd_markdown, jdTerms));
    });
    const copy = button("Copy", "btn-small", () => copyText(a.jd_text || a.jd_markdown, copy));
    copy.setAttribute("aria-label", "Copy the job description as plain text");
    tools.append(field("Highlight", hl, "tr-jd-highlight", "tr-inline"), copy,
                 button("Edit", "btn-small", () => editJd(a, view)));
    sec.append(tools, view);
    return sec;
  }

  function editJd(a, view) {
    const area = el("textarea", "tr-textarea tr-mono");
    area.rows = 18;
    area.value = a.jd_markdown || "";
    const box = el("div", "tr-jd-edit");
    const err = el("p", "tr-error");
    err.setAttribute("role", "alert");
    err.hidden = true;
    const save = async () => {
      if (!area.value.trim()) {
        err.textContent = "The job description can't be empty.";
        err.hidden = false;
        return;
      }
      try {
        const res = await api("PUT", appPath(a.id, "/jd"), {markdown: area.value});
        upsert(res.application);
        toast("Job description saved.");
      } catch (e) {
        err.textContent = e.message;
        err.hidden = false;
      }
    };
    area.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        save();
      }
    });
    box.append(el("p", "muted", "Markdown; a backslash keeps the next character as it is."),
               field("Job description (Markdown)", area, "tr-jd-edit-md"), err,
               button("Save", "btn tr-primary", save), " ", button("Cancel", "btn", () => renderDetail()));
    view.replaceWith(box);
    area.focus();
  }

  async function copyText(text, btn) {
    const done = (ok) => {
      btn.textContent = ok ? "Copied" : "Copy failed";
      setTimeout(() => { if (btn.isConnected) btn.textContent = "Copy"; }, 2500);
    };
    try {
      await navigator.clipboard.writeText(str(text));
      done(true);
    } catch (e) {
      done(false);
      toast("Could not copy; select the text and press Ctrl+C.", "warn");
    }
  }

  function filesPanel(a) {
    const sec = el("section", "tr-section tr-files-panel");
    sec.appendChild(el("h3", "", "CV and files"));
    const files = Array.isArray(a.files) ? a.files : [];
    const viewer = el("div", "tr-viewer");
    if (!files.length) {
      sec.appendChild(el("p", "muted", "No files saved yet. Use Add file."));
      return sec;
    }
    const ul = el("ul", "tr-saved-files");
    for (const f of files) {
      const li = el("li");
      const name = str(f.original_name || f.file);
      li.append(el("span", "tr-kind-label", KIND_LABEL[f.kind] || str(f.kind)), " ",
                el("span", "tr-file-name", name));
      if (f.size) li.append(" ", el("span", "muted", fmtSize(f.size)));
      if (f.kind === "cv" && a.cv && a.cv.file === f.file && a.cv.name && a.cv.name !== name) {
        li.append(" ", el("span", "muted", "(" + a.cv.name + ")"));
      }
      const acts = el("span", "tr-file-actions");
      acts.append(
        button("View", "btn-small", () => showFile(a, f, viewer), "View " + name),
        button("Open", "btn-small", (e) => openFile(a, f.file, e.currentTarget), "Open " + name),
        button("Download", "btn-small", (e) => downloadFile(a, f, e.currentTarget), "Download " + name),
        button("Remove", "btn-small", (e) => removeFile(a, f, e.currentTarget), "Remove " + name));
      li.appendChild(acts);
      ul.appendChild(li);
    }
    sec.append(ul, viewer);
    const first = files.find((f) => a.cv && f.file === a.cv.file) || files.find((f) => f.kind === "cv")
      || files[0];
    showFile(a, first, viewer);
    return sec;
  }

  function blobUrl(a, f, type) {
    const key = a.id + "/" + f.file;
    if (blobUrls.has(key)) return Promise.resolve(blobUrls.get(key));
    if (blobLoads.has(key)) return blobLoads.get(key);        // one download when renders overlap
    const gen = blobGen;
    const load = api("GET", appPath(a.id, "/files/" + enc(f.file)), undefined, {blob: true})
      .then((blob) => {
        // The type is set here, never taken from the file: a PDF is only ever shown as a PDF.
        const url = URL.createObjectURL(new Blob([blob], {type}));
        if (gen === blobGen) blobUrls.set(key, url);
        else setTimeout(() => URL.revokeObjectURL(url), 30000);   // the page moved on
        return url;
      })
      .finally(() => {
        if (blobLoads.get(key) === load) blobLoads.delete(key);
      });
    blobLoads.set(key, load);
    return load;
  }

  function releaseBlobs() {
    blobGen++;
    blobLoads.clear();
    for (const url of blobUrls.values()) {
      try {
        URL.revokeObjectURL(url);
      } catch (e) { /* already gone */ }
    }
    blobUrls.clear();
  }

  async function showFile(a, f, viewer) {
    if (!f) return;
    const ext = extOf(f.file);
    const name = str(f.original_name || f.file);
    viewer.textContent = "";
    viewer.appendChild(el("p", "muted", "Loading " + name + "…"));
    const openBtn = () => button("Open " + name, "btn-small", (e) => openFile(a, f.file, e.currentTarget));
    try {
      if (ext === ".pdf") {
        const url = await blobUrl(a, f, "application/pdf");
        if (!viewer.isConnected) return;
        const frame = el("iframe", "tr-pdf");
        frame.title = name;
        frame.src = url;
        viewer.textContent = "";
        viewer.append(frame, el("p", "muted tr-viewer-note", "If the PDF does not show, use Open."));
        return;
      }
      if (PREVIEW_EXT.includes(ext)) {
        const res = await api("GET", appPath(a.id, "/files/" + enc(f.file) + "/preview"));
        if (!viewer.isConnected) return;
        viewer.textContent = "";
        if (!res.available) {
          viewer.append(el("p", "muted", str(res.reason) || "No preview."), openBtn());
          return;
        }
        viewer.appendChild(previewBlocks(res.blocks));
        if (res.truncated) viewer.appendChild(el("p", "muted", "Preview shortened; use Open for the rest."));
        return;
      }
      viewer.textContent = "";
      viewer.append(el("p", "muted", "No preview for " + (ext || "this kind of") + " files."), openBtn());
    } catch (e) {
      viewer.textContent = "";
      viewer.append(el("p", "tr-error", e.message), openBtn());
    }
  }

  /** The API's plain .docx/.txt preview blocks as text. */
  function previewBlocks(blocks) {
    const box = el("div", "tr-preview");
    let list = null;
    for (const b of Array.isArray(blocks) ? blocks.slice(0, 5000) : []) {
      if (!b || typeof b !== "object") continue;
      if (b.type === "list_item") {
        if (!list) {
          list = el("ul");
          box.appendChild(list);
        }
        list.appendChild(el("li", "", str(b.text)));
        continue;
      }
      list = null;
      if (b.type === "heading") {
        const lvl = Math.min(6, Math.max(1, Number(b.level) || 1) + 3);
        box.appendChild(el("h" + lvl, "", str(b.text)));
      } else {
        box.appendChild(el("p", b.type === "cell" ? "tr-cell-text" : "", str(b.text)));
      }
    }
    return box;
  }

  async function openFile(a, name, opener) {
    if (!name) return;
    await simplePost(appPath(a.id, "/files/" + enc(name) + "/open"), "Opened in its app.", opener);
  }

  async function simplePost(path, okText, opener) {
    if (opener) opener.disabled = true;
    try {
      await api("POST", path);
      if (okText) toast(okText);
    } catch (e) {
      toastError(e);
    }
    if (opener && opener.isConnected) opener.disabled = false;
  }

  async function downloadFile(a, f, opener) {
    if (opener) opener.disabled = true;
    try {
      const blob = await api("GET", appPath(a.id, "/files/" + enc(f.file)), undefined, {blob: true});
      saveBlob(blob, str(f.original_name || f.file));
    } catch (e) {
      toastError(e);
    }
    if (opener && opener.isConnected) opener.disabled = false;
  }

  async function removeFile(a, f, opener) {
    const ok = await confirmModal("Remove " + str(f.original_name || f.file) + " from this application?"
      + " The file moves to trash/ in your data folder.", "Remove", true, opener);
    if (!ok) return;
    try {
      const res = await api("DELETE", appPath(a.id, "/files/" + enc(f.file)));
      const key = a.id + "/" + f.file;
      if (blobUrls.has(key)) {
        URL.revokeObjectURL(blobUrls.get(key));
        blobUrls.delete(key);
      }
      upsert(res.application);
      toast("File moved to the trash folder.");
    } catch (e) {
      toastError(e);
    }
  }

  function timeline(a) {
    const sec = el("section", "tr-section tr-history");
    sec.appendChild(el("h3", "", "History"));
    const entries = [];
    for (const h of Array.isArray(a.status_history) ? a.status_history : []) {
      if (h && typeof h === "object") entries.push({at: str(h.at), kind: "status", h});
    }
    for (const l of Array.isArray(a.job_links) ? a.job_links : []) {
      if (l && typeof l === "object") entries.push({at: str(l.at), kind: "link", l});
    }
    entries.sort((x, y) => (x.at < y.at ? -1 : x.at > y.at ? 1 : 0));
    if (!entries.length) {
      sec.appendChild(el("p", "muted", "No history."));
      return sec;
    }
    const ol = el("ol", "tr-timeline");
    for (const e of entries) {
      const li = el("li");
      const t = el("time", "tr-tl-time", fmtDateTime(e.at));
      t.setAttribute("datetime", e.at);
      if (e.kind === "status") {
        li.append(chip(str(e.h.status)), " ", t);
        if (e.h.interview_at) {
          li.appendChild(el("span", "tr-tl-iv", " · Interview on " + fmtDateTime(e.h.interview_at)));
        }
        if (e.h.note) li.appendChild(el("p", "tr-tl-note", str(e.h.note)));
      } else {
        const prev = e.l.previous_snapshot && typeof e.l.previous_snapshot === "object"
          ? e.l.previous_snapshot : {};
        li.append(el("span", "tr-chip", "Linked"), " ", t,
                  el("p", "tr-tl-note", "Moved to a new posting (" + str(e.l.to) + "); before: "
                    + (str(prev.title) || str(e.l.from)) + "."));
      }
      ol.appendChild(li);
    }
    sec.appendChild(ol);
    return sec;
  }

  function editDialog(a, opener) {
    const dlg = modal("Edit: " + jobLabel(a));
    const dApplied = input("date", a.date_applied || "");
    const follow = input("date", a.follow_up || "");
    const contact = input("text", a.contact || "");
    contact.maxLength = 2000;
    const notes = el("textarea", "tr-textarea");
    notes.rows = 6;
    notes.value = a.notes || "";
    const err = el("p", "tr-error");
    err.setAttribute("role", "alert");
    err.hidden = true;
    dlg.body.append(field("Date applied", dApplied, "tr-ed-date"),
                    field("Follow up on", follow, "tr-ed-follow"),
                    field("Contact", contact, "tr-ed-contact"),
                    field("Notes", notes, "tr-ed-notes"), err);
    const save = async () => {
      if ((dApplied.value && !realDay(dApplied.value)) || (follow.value && !realDay(follow.value))) {
        err.textContent = "Dates must be real days.";
        err.hidden = false;
        return;
      }
      saveBtn.disabled = true;
      try {
        const res = await api("PATCH", appPath(a.id), {date_applied: dApplied.value || null,
                                                       follow_up: follow.value || null,
                                                       contact: contact.value, notes: notes.value});
        upsert(res.application);
        dlg.close("saved");
        toast("Saved.");
      } catch (e) {
        err.textContent = e.message;
        err.hidden = false;
        saveBtn.disabled = false;
      }
    };
    const saveBtn = button("Save", "btn tr-primary", save);
    dlg.box.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        save();
      }
    });
    dlg.foot.append(button("Cancel", "btn", () => dlg.close(null)), saveBtn);
    dlg.open(opener);
    notes.focus();
  }

  function addFileDialog(a, opener) {
    let saving = false;
    let picker = null;
    const dlg = modal("Add file: " + jobLabel(a), "tr-wide", async () => {
      if (saving) return false;
      if (!picker || !picker.pending().length) return true;
      return confirmModal("Close without saving? The files you added are not saved.",
                          "Close without saving", true);
    });
    picker = filePicker({appId: a.id, wantCv: !a.cv, dropTarget: dlg.box});
    const msg = el("p", "tr-status-line");
    msg.setAttribute("role", "status");
    dlg.body.append(picker.node, msg);
    const save = async () => {
      if (!picker.pending().length) {
        msg.textContent = "Add a file first.";
        msg.classList.add("tr-error");
        return;
      }
      if (saving) return;
      saving = true;
      saveBtn.disabled = true;
      msg.classList.remove("tr-error");
      msg.textContent = "Saving…";
      try {
        const up = await uploadAll(a.id, picker);
        if (up.application) upsert(up.application);
        saving = false;
        dlg.close("saved");
        toast("File saved.");
        for (const note of up.notes) toast(note, "warn", true);
      } catch (e) {
        msg.textContent = e.message;
        msg.classList.add("tr-error");
        saveBtn.disabled = false;
      } finally {
        saving = false;
      }
    };
    const saveBtn = button("Save", "btn tr-primary", save);
    dlg.box.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        save();
      }
    });
    dlg.foot.append(button("Cancel", "btn", () => dlg.cancel()), saveBtn);
    dlg.open(opener);
  }

  async function deleteApp(a, opener) {
    const ok = await confirmModal("Delete the application \"" + jobLabel(a) + "\"? Its folder, with"
      + " the job description and files, moves to trash/ in your data folder.",
                                  "Move to trash", true, opener);
    if (!ok) return;
    try {
      await api("DELETE", appPath(a.id));
      removeApp(a.id);
      navigate("applications");
      toast("Moved to the trash folder: " + jobLabel(a) + ".");
    } catch (e) {
      toastError(e);
    }
  }

  // ------------------------------------------------------------ small shared pieces (T5)

  function statusLine(id) {
    const p = el("p", "tr-status-line");
    p.setAttribute("role", "status");
    if (id) p.id = id;
    return p;
  }

  function sayIn(line, text, isError) {
    line.textContent = text;
    line.classList.toggle("tr-error", Boolean(isError));
  }

  /** Disables btn, shows "Working…", then fn()'s text (or the error) in line.
   *  If fn re-rendered the view, the new line with the same id gets the text. */
  async function runAction(btn, line, fn) {
    const hadFocus = Boolean(btn) && document.activeElement === btn;
    if (btn) btn.disabled = true;
    sayIn(line, "Working…");
    const target = () => (line.isConnected || !line.id ? line : $(line.id) || line);
    try {
      const text = await fn();
      if (text !== undefined) sayIn(target(), text);
    } catch (e) {
      sayIn(target(), e && e.message ? e.message : String(e), true);
    }
    // The view may have been rebuilt: the button with the same id takes the focus back.
    const b = btn && (btn.isConnected ? btn : (btn.id ? $(btn.id) : null));
    if (!b) return;
    if (b === btn) b.disabled = false;
    if (b.id === "tr-set-load") b.disabled = !pagesAtLoad;
    const now = document.activeElement;
    if (hadFocus && (!now || now === btn || now === document.body || !now.isConnected)) b.focus();
  }

  /** Saves a Blob as a download named `name` (no navigation, revoked later). */
  function saveBlob(blob, name, type) {
    const url = URL.createObjectURL(new Blob([blob], {type: type || "application/octet-stream"}));
    const link = el("a");
    link.href = url;
    link.download = name;
    link.hidden = true;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
  }

  function hint(text) {
    return el("p", "muted tr-hint", text);
  }

  // ------------------------------------------------------------ Add manually (TRACKER_SPEC 5.5)

  /** A job the scraper doesn't cover: company, title, link, location, status
   *  and dates, pasted JD, dropped CV. Manual records have job_id null. */
  function addManualDialog(opener) {
    if (needsSetup) {
      firstRunDialog(opener);
      return;
    }
    const st = {created: null, statusDone: false, saving: false, dirty: false, sentFields: null,
                sentJd: null};
    let picker = null;
    const dlg = modal("Add an application by hand", "tr-manual tr-wide", async () => {
      if (st.saving) return false;
      if (!st.dirty) return true;
      return confirmModal("Close without saving? What you typed and the files you added are not saved.",
                          "Close without saving", true);
    });
    const company = input("text");
    company.maxLength = 200;
    company.required = true;
    company.autocomplete = "off";
    const title = input("text");
    title.maxLength = 300;
    title.required = true;
    title.autocomplete = "off";
    const link = input("url");
    link.maxLength = 2000;
    link.placeholder = "https://…";
    const location = input("text");
    location.maxLength = 300;
    const status = statusSelect("Applied", "Status", false);
    const dateApplied = input("date", today());
    const followUp = input("date");
    const contact = input("text");
    contact.maxLength = 2000;
    const notes = el("textarea", "tr-textarea");
    notes.rows = 3;
    const jd = el("textarea", "tr-textarea");
    jd.rows = 10;
    jd.placeholder = "Paste the job description here (postings disappear, so keep a copy)";
    for (const c of [company, title, link, location, dateApplied, followUp, contact, notes, jd]) {
      c.addEventListener("input", () => { st.dirty = true; });
    }
    const dateField = field("Date applied", dateApplied, "tr-mn-date");
    const syncDate = () => { dateField.hidden = status.value === "Saved"; };
    status.addEventListener("change", () => {
      st.dirty = true;
      status.setAttribute("data-status", status.value);
      syncDate();
    });

    const jobSec = el("section", "tr-section tr-fields");
    jobSec.append(el("h3", "tr-full", "Job"),
                  field("Company (required)", company, "tr-mn-company"),
                  field("Job title (required)", title, "tr-mn-title", "tr-grow"),
                  field("Link to the posting", link, "tr-mn-url", "tr-grow"),
                  field("Location", location, "tr-mn-location"));
    const stSec = el("section", "tr-section tr-fields");
    stSec.append(el("h3", "tr-full", "Status"),
                 field("Status", status, "tr-mn-status"), dateField,
                 field("Follow up on (optional)", followUp, "tr-mn-follow"),
                 field("Contact (optional)", contact, "tr-mn-contact", "tr-grow"),
                 field("Notes", notes, "tr-mn-notes", "tr-full"));
    const jdSec = el("section", "tr-section");
    jdSec.append(el("h3", "", "Job description"),
                 field("Job description (pasted text)", jd, "tr-mn-jd"));
    const filesSec = el("section", "tr-section");
    filesSec.appendChild(el("h3", "", "CV and other files"));
    picker = filePicker({appId: null, wantCv: true, dropTarget: dlg.box, onChange: () => { st.dirty = true; }});
    filesSec.appendChild(picker.node);
    const line = statusLine();
    const saveBtn = button("Save", "btn tr-primary", () => save());
    saveBtn.title = "Ctrl+Enter (Cmd+Enter on a Mac)";
    dlg.body.append(jobSec, stSec, jdSec, filesSec);
    dlg.foot.append(line, button("Cancel", "btn", () => dlg.cancel()), saveBtn);
    dlg.box.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
        e.preventDefault();
        save();
      }
    });

    function problem() {
      if (!company.value.trim()) return [company, "Enter the company."];
      if (!title.value.trim()) return [title, "Enter the job title."];
      if (link.value.trim() && !safeHref(link.value.trim())) {
        return [link, "The link must start with http:// or https://."];
      }
      if (status.value !== "Saved" && dateApplied.value && !realDay(dateApplied.value)) {
        return [dateApplied, "The date applied must be a real day."];
      }
      if (followUp.value && !realDay(followUp.value)) return [followUp, "The follow-up date must be a real day."];
      return null;
    }

    async function save() {
      if (st.saving) return;
      const bad = st.statusDone ? null : problem();
      if (bad) {
        sayIn(line, bad[1], true);
        bad[0].focus();
        return;
      }
      if (followUp.value && !realDay(followUp.value)) {
        sayIn(line, "The follow-up date must be a real day.", true);
        return;
      }
      const fields = {follow_up: followUp.value || null, contact: contact.value, notes: notes.value};
      if (status.value !== "Saved" && status.value !== "Withdrawn") {
        fields.date_applied = dateApplied.value || today();
      }
      const jdBody = jd.value.trim() ? {text: jd.value} : null;
      st.saving = true;
      saveBtn.disabled = true;
      sayIn(line, "Saving…");
      try {
        let appId = st.created;
        if (!st.statusDone) {
          const body = {company: company.value.trim(), title: title.value.trim(), status: status.value,
                        fields};
          if (link.value.trim()) body.url = link.value.trim();
          if (location.value.trim()) body.location = location.value.trim();
          if (jdBody) body.jd = jdBody;
          const res = await api("POST", "/applications/manual", body);
          appId = st.created = res.application.id;
          st.statusDone = true;
          st.sentFields = fields;
          st.sentJd = jdBody;
          picker.setAppId(appId);
          upsert(res.application);
          // Saved now: company, title, link, location and status change through the detail.
          for (const c of [company, title, link, location, status]) c.disabled = true;
        } else {
          await saveChanges(appId, st, fields, jdBody);
        }
        const up = await uploadAll(appId, picker);
        if (up.application) upsert(up.application);
        st.dirty = false;
        st.saving = false;
        dlg.close("saved");
        toast("Added: " + title.value.trim() + " at " + company.value.trim() + ".");
        for (const note of up.notes) toast(note, "warn", true);
        navigate("app", appId);
      } catch (e) {
        sayIn(line, e.message + (st.statusDone ? " The application itself is saved; Save again to"
          + " retry the rest." : ""), true);
      } finally {
        st.saving = false;
        saveBtn.disabled = false;
      }
    }

    syncDate();
    dlg.open(opener);
    company.focus();
  }

  // ------------------------------------------------------------ CVs view (TRACKER_SPEC 5.6)

  let cvList = null;
  let cvSeq = 0;
  let cvSelected = null;

  function buildCvsView() {
    const sec = el("section", "panel tr-view tr-cvs");
    sec.id = "tr-cvs";
    sec.hidden = true;
    sec.setAttribute("aria-labelledby", "tr-cvs-h");
    const h = el("h2", "tr-view-title", "CVs");
    h.id = "tr-cvs-h";
    h.tabIndex = -1;
    ui.cvsMsg = el("p", "result-count");
    ui.cvsMsg.setAttribute("role", "status");
    const wrap = el("div", "table-wrap");
    const table = el("table", "jobs tr-cvs-table");
    table.appendChild(el("caption", "sr-only", "CV files you used"));
    const thead = el("thead");
    const tr = el("tr");
    for (const [cls, text] of [["name", "Name"], ["file", "File"], ["first", "First used"],
                               ["last", "Last used"], ["uses", "Used for"], ["preview", "Preview"]]) {
      const th = el("th", "tr-cv-" + cls, text);
      th.scope = "col";
      tr.appendChild(th);
    }
    thead.appendChild(tr);
    ui.cvsBody = el("tbody");
    table.append(thead, ui.cvsBody);
    wrap.appendChild(table);
    ui.cvsTable = table;
    const prev = el("section", "tr-section tr-cv-preview");
    ui.cvsPreviewTitle = el("h3", "", "Preview");
    ui.cvsViewer = el("div", "tr-viewer");
    ui.cvsViewer.appendChild(el("p", "muted", "Choose a CV to preview it."));
    prev.append(ui.cvsPreviewTitle, ui.cvsViewer);
    sec.append(h, hint("One row per distinct CV file: the same file used for several applications"
      + " counts once. Give each a name you recognize, e.g. \"CV v3 – packaging\"."), ui.cvsMsg, wrap, prev);
    return sec;
  }

  async function loadCvs() {
    const seq = ++cvSeq;
    if (needsSetup) {
      ui.cvsBody.textContent = "";
      ui.cvsTable.hidden = true;
      sayIn(ui.cvsMsg, "Set up a data folder first (Settings).", true);
      return;
    }
    sayIn(ui.cvsMsg, "Loading…");
    try {
      const res = await api("GET", "/cvs");
      if (seq !== cvSeq) return;
      cvList = Array.isArray(res.cvs) ? res.cvs.filter((c) => c && typeof c.sha256 === "string") : [];
    } catch (e) {
      if (seq !== cvSeq) return;
      sayIn(ui.cvsMsg, "Could not load the CVs: " + e.message, true);
      return;
    }
    renderCvs();
  }

  function cvUses(c) {
    const seen = new Set();
    const out = [];
    for (const u of Array.isArray(c.uses) ? c.uses : []) {
      if (!u || typeof u.app_id !== "string" || seen.has(u.app_id)) continue;
      seen.add(u.app_id);
      out.push(u);
    }
    return out;
  }

  function renderCvs() {
    const list = cvList || [];
    ui.cvsBody.textContent = "";
    ui.cvsTable.hidden = !list.length;
    sayIn(ui.cvsMsg, list.length ? (list.length === 1 ? "1 CV" : list.length + " different CVs")
      : "No CVs saved yet. Add one in the Applied panel or with Add file in an application.");
    const now = today();
    for (const c of list) {
      const tr = el("tr", "tr-cv-row");
      tr.setAttribute("data-sha", c.sha256);
      if (c.sha256 === cvSelected) tr.classList.add("is-selected");
      const shown = str(c.display_name) || "CV";
      const nameIn = input("text", str(c.name));
      nameIn.maxLength = 100;
      nameIn.placeholder = shown;
      nameIn.setAttribute("aria-label", "Name for " + shown);
      const saveName = button("Save name", "btn-small", () => renameCv(c, nameIn, saveName),
                              "Save the name for " + shown);
      nameIn.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          renameCv(c, nameIn, saveName);
        }
      });
      const tdName = el("td", "tr-cv-name");
      tdName.append(nameIn, " ", saveName);
      const uses = cvUses(c);
      const first = uses[0] || {};
      const tdUses = el("td", "tr-cv-uses");
      tdUses.appendChild(el("span", "", plural(uses.length, "application")));
      const ul = el("ul", "tr-cv-apps");
      for (const u of uses.slice(0, 10)) {
        const li = el("li");
        const a = el("a", "", (str(u.company) || "?") + " · " + (str(u.title) || "(untitled)"));
        a.href = HASH_PREFIX + "application/" + enc(u.app_id);
        li.appendChild(a);
        ul.appendChild(li);
      }
      if (uses.length > 10) ul.appendChild(el("li", "muted", "and " + (uses.length - 10) + " more"));
      tdUses.appendChild(ul);
      const tdPrev = el("td", "tr-cv-preview-cell");
      tdPrev.appendChild(button("Preview", "btn-small", () => selectCv(c), "Preview " + shown));
      tr.append(tdName, el("td", "tr-cv-file", str(first.original_name || (c.preview && c.preview.file))),
                el("td", "tr-cv-first", c.first_used ? fmtDay(c.first_used, now) : "—"),
                el("td", "tr-cv-last", c.last_used ? fmtDay(c.last_used, now) : "—"), tdUses, tdPrev);
      tr.addEventListener("click", (e) => {
        const t = e.target;
        if (t && t.closest && t.closest("input, button, a, select, textarea")) return;
        selectCv(c);
      });
      ui.cvsBody.appendChild(tr);
    }
    const sel = list.find((c) => c.sha256 === cvSelected);
    if (!sel) {
      cvSelected = null;
      ui.cvsPreviewTitle.textContent = "Preview";
      ui.cvsViewer.textContent = "";
      ui.cvsViewer.appendChild(el("p", "muted", list.length ? "Choose a CV to preview it." : ""));
    }
  }

  function selectCv(c) {
    if (!c.preview || typeof c.preview.app_id !== "string" || typeof c.preview.file !== "string") return;
    cvSelected = c.sha256;
    for (const tr of ui.cvsBody.querySelectorAll("tr")) {
      tr.classList.toggle("is-selected", tr.getAttribute("data-sha") === c.sha256);
    }
    ui.cvsPreviewTitle.textContent = "Preview: " + (str(c.display_name) || "CV");
    showFile({id: c.preview.app_id}, {file: c.preview.file, original_name: str(c.display_name) || c.preview.file},
             ui.cvsViewer);
  }

  async function renameCv(c, nameIn, btn) {
    btn.disabled = true;
    try {
      const res = await api("PUT", "/cvs/" + enc(c.sha256) + "/name", {name: nameIn.value.trim()});
      c.name = res.name || null;
      const firstUse = cvUses(c)[0] || {};
      c.display_name = res.name || firstUse.original_name || c.display_name;
      toast(res.name ? "Name saved: " + res.name + "." : "Name removed.");
      renderCvs();
      reloadApps({keepPage: true});  // the "CV used" column shows the name
    } catch (e) {
      toastError(e);
      if (btn.isConnected) btn.disabled = false;
    }
  }

  // ------------------------------------------------------------ Settings (TRACKER_SPEC 5.7)

  let settingsData = null;
  let settingsSeq = 0;
  let pagesAtLoad = "";             // the page's CSP allows fetches to this Pages origin only

  function buildSettingsView() {
    const sec = el("section", "panel tr-view tr-settings");
    sec.id = "tr-settings";
    sec.hidden = true;
    sec.setAttribute("aria-labelledby", "tr-settings-h");
    const h = el("h2", "tr-view-title", "Settings");
    h.id = "tr-settings-h";
    h.tabIndex = -1;
    ui.settingsBody = el("div", "tr-settings-body");
    sec.append(h, ui.settingsBody);
    return sec;
  }

  async function loadSettings() {
    const seq = ++settingsSeq;
    ui.settingsBody.textContent = "";
    ui.settingsBody.appendChild(el("p", "muted", "Loading…"));
    try {
      const res = await api("GET", "/settings");
      if (seq !== settingsSeq) return;
      settingsData = res;
    } catch (e) {
      if (seq !== settingsSeq) return;
      ui.settingsBody.textContent = "";
      ui.settingsBody.appendChild(el("p", "tr-error", "Could not load the settings: " + e.message));
      return;
    }
    renderSettings();
  }

  /** The server's note on a saved Pages address it can't use (not fatal: the
   *  data folder still works), shown next to the address field; "" when none. */
  function pagesErrorNote(state, id) {
    const msg = state && typeof state.pages_url_error === "string" ? state.pages_url_error.trim() : "";
    if (!msg) return "";
    const p = el("p", "tr-error tr-pages-error", "The saved address can't be used: " + endSentence(msg)
      + " Correct it (or clear it) and save.");
    p.id = id;
    return p;
  }

  /** Settings may be on screen before setup-state told us the Pages address. */
  function syncLoadButton() {
    const b = $("tr-set-load");
    if (b) b.disabled = !pagesAtLoad;
  }

  function setSection(title, id) {
    const s = el("section", "tr-section tr-set");
    s.setAttribute("aria-labelledby", id);
    const h = el("h3", "", title);
    h.id = id;
    s.appendChild(h);
    return s;
  }

  async function putSettings(patch) {
    const res = await api("PUT", "/settings", patch);
    settingsData = res;
    return res;
  }

  function renderSettings() {
    const d = settingsData || {};
    const s = d.settings && typeof d.settings === "object" ? d.settings : {};
    const body = ui.settingsBody;
    const active = document.activeElement;
    const focusId = active && body.contains(active) ? active.id : "";
    body.textContent = "";

    // data folder
    const folderSec = setSection("Data folder", "tr-set-h-folder");
    if (d.setup_error) folderSec.appendChild(el("p", "tr-error", "This folder can't be used: " + str(d.setup_error)));
    if (!d.configured && !d.setup_error) folderSec.appendChild(el("p", "tr-warn-text", "No data folder yet."));
    const folder = input("text", str(s.data_folder));
    folder.spellcheck = false;
    folder.autocomplete = "off";
    const folderLine = statusLine("tr-set-folder-msg");
    const saveFolder = button("Save folder", "btn tr-primary", () => runAction(saveFolder, folderLine, async () => {
      const value = folder.value.trim();
      if (!value) throw new Error("Enter a folder.");
      if (value === str(s.data_folder) && d.configured && !d.data_folder_override) return "No change.";
      const ok = await confirmModal("Use " + value + " as the data folder? The tracker switches to it;"
        + " it does not move applications saved in the current folder (move the folder yourself"
        + " first to keep them).", "Use this folder", false, saveFolder);
      if (!ok) return "Not changed.";
      try {
        await putSettings({data_folder: value});
      } catch (e) {
        if (e.code === "paths_too_long") {
          throw new Error("Not changed: some file names would be too long for Windows there ("
            + str(e.body.count) + " of them, e.g. " + str(e.body.longest) + "). Pick a shorter folder path.");
        }
        throw e;
      }
      await afterSetup();
      renderSettings();
      return "Saved. The tracker now uses " + str(settingsData.settings && settingsData.settings.data_folder) + ".";
    }));
    saveFolder.id = "tr-set-save-folder";
    const tools = el("div", "tr-tools");
    if (d.default_data_folder) {
      const suggested = button("Use the suggested folder", "btn-small", () => {
        folder.value = str(d.default_data_folder);
        folder.focus();
      });
      suggested.id = "tr-set-suggested";
      tools.appendChild(suggested);
    }
    const openFolder = button("Open data folder", "btn-small", (e) => simplePost("/open-data-folder",
                                                                                "Opened the data folder.", e.currentTarget));
    openFolder.id = "tr-set-open-folder";
    tools.appendChild(openFolder);
    folderSec.append(field("Data folder", folder, "tr-set-folder", "tr-grow"),
                     hint("Each application gets its own folder here, with the job description and copies"
                       + " of your files. Not inside the semi-jobs repository (the tracker refuses that)."
                       + " A OneDrive or Dropbox folder lets you open report.html on your phone."));
    if (d.data_folder_override) {
      folderSec.appendChild(hint("This run uses the folder given with --data-folder. Saving here makes"
        + " a folder the permanent choice."));
    }
    folderSec.append(tools, saveFolder, folderLine);
    body.appendChild(folderSec);

    // job list
    const jobsSec = setSection("Job list", "tr-set-h-jobs");
    jobsSec.appendChild(el("p", "", d.jobs_loaded
      ? "The tracker reads " + str(d.jobs_count) + " open and " + str(d.closed_count)
        + " recently closed postings from " + str(d.jobs_dir) + "."
      : "No job list found at " + str(d.jobs_dir) + ". Posting closed and repost hints need it."));
    const pages = input("url", str(s.pages_url));
    pages.placeholder = DEFAULT_PAGES_URL;
    pages.spellcheck = false;
    const pagesLine = statusLine("tr-set-pages-msg");
    const savePages = button("Save address", "btn", () => runAction(savePages, pagesLine, async () => {
      const raw = pages.value.trim();
      const value = raw ? pagesUrl(raw) : "";
      if (raw && !value) throw new Error("Use a plain https:// address, without a user name or password, e.g. " + DEFAULT_PAGES_URL);
      await putSettings({pages_url: value});
      renderSettings();
      return value === pagesAtLoad ? "Saved." : "Saved. Reload the page before loading from the new address.";
    }));
    savePages.id = "tr-set-save-pages";
    const loadLine = statusLine("tr-set-load-msg");
    const loadPages = button("Load from my published site", "btn", () => runAction(loadPages, loadLine, async () => {
      if (!pagesAtLoad) throw new Error("Save the address of your published site first, then reload the page.");
      let res;
      try {
        res = await host.loadJobsFrom(pagesAtLoad);
      } catch (e) {
        throw new Error("Could not load " + pagesAtLoad + "data/jobs.json (" + (e && e.message ? e.message : e)
          + "). Check the address; after changing it, reload the page.");
      }
      return "Showing " + plural(res.count, "job") + " from your published site" + (res.generated_at
        ? " (updated " + fmtDateTime(res.generated_at) + ")" : "") + " in this tab. Reload the page to go back"
        + " to the local list.";
    }));
    loadPages.id = "tr-set-load";
    loadPages.disabled = !pagesAtLoad;      // syncLoadButton() updates it later
    jobsSec.append(field("Address of your published job site", pages, "tr-set-pages", "tr-grow"),
                   pagesErrorNote(d, "tr-set-pages-error"), savePages, pagesLine,
                   hint("Secondary option: if the local list is old, show the published one in this tab."
                     + " Posting closed, reposts and Needs attention keep using the local list."),
                   loadPages, loadLine);
    body.appendChild(jobsSec);

    // statuses and reminders
    const stSec = setSection("Statuses and reminders", "tr-set-h-statuses");
    const list = el("textarea", "tr-textarea");
    const stList = Array.isArray(s.statuses) ? s.statuses : statuses;
    list.value = stList.join("\n");
    list.rows = Math.min(14, stList.length + 2);
    const stLine = statusLine("tr-set-st-msg");
    const saveSt = button("Save statuses", "btn", () => runAction(saveSt, stLine, async () => {
      const parsed = parseStatuses(list.value);
      if (parsed.error) throw new Error(parsed.error);
      await putSettings({statuses: parsed.list});
      statuses = parsed.list.slice();
      buildStatusFilterOptions();
      host.rerender({keepPage: true});
      renderSettings();
      return "Saved.";
    }));
    saveSt.id = "tr-set-save-statuses";
    const stale = input("number", String(s.stale_days === undefined ? "" : s.stale_days));
    stale.min = "1";
    stale.max = "365";
    stale.step = "1";
    const staleLine = statusLine("tr-set-stale-msg");
    const saveStale = button("Save days", "btn", () => runAction(saveStale, staleLine, async () => {
      const n = Number(stale.value);
      if (!Number.isInteger(n) || n < 1 || n > 365) throw new Error("Enter a whole number from 1 to 365.");
      await putSettings({stale_days: n});
      reloadAttention();
      renderSettings();
      return "Saved.";
    }));
    saveStale.id = "tr-set-save-stale";
    stSec.append(field("Statuses, one per line, in order", list, "tr-set-statuses", "tr-grow"),
                 hint("Saved and Applied are required. Renaming a status does not change applications"
                   + " that already have the old name."), saveSt, stLine,
                 field("Remind me about Applied or Assessment with no change after (days)", stale,
                       "tr-set-stale"), saveStale, staleLine);
    body.appendChild(stSec);

    // search and backups
    const mSec = setSection("Search index and backups", "tr-set-h-maint");
    const idxLine = statusLine("tr-set-idx-msg");
    const rebuild = button("Rebuild search index", "btn", () => runAction(rebuild, idxLine, async () => {
      const res = await api("POST", "/index/rebuild");
      const c = res.counts && typeof res.counts === "object" ? res.counts : {};
      const parts = Object.keys(c).filter((k) => typeof c[k] === "number").map((k) => k + " " + c[k]);
      if (current.view === "applications" && appsQuery.q) runSearch();
      return "Search index rebuilt" + (parts.length ? " (" + parts.join(", ") + ")." : ".");
    }));
    rebuild.id = "tr-set-rebuild";
    const bkLine = statusLine("tr-set-bk-msg");
    const backup = button("Back up now", "btn", () => runAction(backup, bkLine, async () => {
      const res = await api("POST", "/backup");
      const kept = Array.isArray(res.kept) ? res.kept.length : 0;
      return "Saved " + str(res.path) + (res.size ? " (" + fmtSize(res.size) + ")" : "") + ". Keeping the"
        + " newest " + plural(kept, "backup") + " in backups/"
        + (Array.isArray(res.deleted) && res.deleted.length ? "; removed " + res.deleted.length + " older." : ".");
    }));
    backup.id = "tr-set-backup";
    mSec.append(hint("Search uses " + (d.index_mode === "fts5" ? "full-text search" : d.index_mode === "like"
      ? "simple matching (full-text search is not available in this Python)" : "an index that is not open yet")
      + ". Rebuild it if search results look wrong."), rebuild, idxLine,
                hint("A zip of the data folder goes into its backups/ folder; the newest 10 are kept."),
                backup, bkLine);
    body.appendChild(mSec);

    // exports
    const exSec = setSection("Export", "tr-set-h-export");
    const withJd = input("checkbox");
    withJd.id = "tr-set-csv-jd";
    const withJdLabel = el("label", "tr-check");
    withJdLabel.append(withJd, " Include the job description text");
    const csvLine = statusLine("tr-set-csv-msg");
    const csv = button("Download CSV", "btn", () => runAction(csv, csvLine, async () => {
      const blob = await api("GET", "/export/csv?include_jd=" + (withJd.checked ? "1" : "0"), undefined,
                             {blob: true});
      saveBlob(blob, "job-applications-" + today() + ".csv", "text/csv");
      return "Downloaded job-applications-" + today() + ".csv.";
    }));
    csv.id = "tr-set-csv";
    const icsLine = statusLine("tr-set-ics-msg");
    const ics = button("Export calendar (.ics)", "btn", () => runAction(ics, icsLine, async () => {
      const res = await api("POST", "/export/ics");
      const n = Number(res.events) || 0;
      return "Wrote " + plural(n, "event") + " (interviews and follow-ups) to " + str(res.path)
        + ". Import that file in your calendar app.";
    }));
    ics.id = "tr-set-ics";
    exSec.append(hint("One row per application, for a spreadsheet."), withJdLabel, csv, csvLine,
                 hint("Interviews and follow-up dates as a calendar file in the data folder."), ics, icsLine);
    body.appendChild(exSec);

    // import marks
    body.appendChild(importMarksSection());

    // tour
    const tourSec = setSection("Help", "tr-set-h-help");
    const tour = button("Show the tour", "btn", (e) => showTour(e.currentTarget));
    tour.id = "tr-set-tour";
    tourSec.appendChild(tour);
    body.appendChild(tourSec);

    if (focusId) {
      const again = $(focusId);
      if (again) again.focus();
    }
  }

  function importMarksSection() {
    const sec = setSection("Import marks from the public site", "tr-set-h-marks");
    const pick = input("file");
    pick.accept = ".json,application/json";
    const line = statusLine();
    const planBox = el("div", "tr-marks-plan");
    sec.append(hint("On the public site, use \"Export my marks\" at the bottom of the page, then choose"
      + " that file here. You see what would happen before anything is saved; existing applications"
      + " are never changed."), field("Marks file (.json)", pick, "tr-set-marks"), line, planBox);
    pick.addEventListener("change", async () => {
      const f = pick.files && pick.files[0];
      planBox.textContent = "";
      if (!f) return;
      let data;
      try {
        if (!f.size) throw new Error("That file is empty.");
        if (f.size > MARKS_FILE_MAX) throw new Error("That file is too large for a marks file.");
        sayIn(line, "Reading " + f.name + "…");
        try {
          data = JSON.parse(await f.text());
        } catch (e) {
          throw new Error("That is not a marks file (it is not JSON).");
        }
        if (!data || typeof data !== "object" || Array.isArray(data) || !data.marks
            || typeof data.marks !== "object") {
          throw new Error("That is not a file from \"Export my marks\".");
        }
        let plan;
        try {
          plan = await api("POST", "/marks/plan", data);
        } catch (e) {
          if (e.status === 400) throw new Error("This marks file can't be read: " + str(e.body.error) + ".");
          throw e;
        }
        sayIn(line, f.name + ": " + marksPlanSummary(plan) + ".");
        renderMarksPlan(planBox, plan, data, line, pick);
      } catch (e) {
        sayIn(line, e.message, true);
      }
    });
    return sec;
  }

  const ID_LIST_MAX = 50;

  /** A list of job ids (text only), the first ID_LIST_MAX plus "and N more". */
  function idList(items) {
    const ul = el("ul", "tr-marks-list tr-id-list");
    for (const t of items.slice(0, ID_LIST_MAX)) ul.appendChild(el("li", "", t));
    if (items.length > ID_LIST_MAX) ul.appendChild(el("li", "muted", "and " + (items.length - ID_LIST_MAX) + " more"));
    return ul;
  }

  function renderMarksPlan(box, plan, data, line, pick) {
    box.textContent = "";
    const create = Array.isArray(plan.create) ? plan.create : [];
    const skip = Array.isArray(plan.skip) ? plan.skip : [];
    const unknown = Array.isArray(plan.unknown) ? plan.unknown : [];
    if (plan.jobs_loaded === false) {
      box.appendChild(el("p", "tr-warn-text", "The job list could not be read, so marks can't be matched"
        + " to jobs. Check the job list in Settings first."));
    }
    if (create.length) {
      box.appendChild(el("h4", "", "Will be added (" + create.length + ")"));
      const ul = el("ul", "tr-marks-list");
      for (const c of create.slice(0, 30)) {
        ul.appendChild(el("li", "", str(c.status) + (c.date ? " " + str(c.date) : "") + " · "
          + (str(c.company) || "?") + " · " + (str(c.title) || str(c.job_id))));
      }
      if (create.length > 30) ul.appendChild(el("li", "muted", "and " + (create.length - 30) + " more"));
      box.appendChild(ul);
    }
    if (skip.length) {
      box.appendChild(el("h4", "", "Already tracked, left as they are (" + skip.length + ")"));
      box.appendChild(idList(skip.map((x) => (x && typeof x === "object"
        ? str(x.job_id) + (x.reason ? " (" + str(x.reason) + ")" : "") : str(x)))));
    }
    if (unknown.length) {
      box.appendChild(el("h4", "", "Unknown, not imported (" + unknown.length + ")"));
      box.appendChild(hint("Not in the job list: closed more than 30 days ago, or from another site."));
      box.appendChild(idList(unknown.map((x) => str(x))));
    }
    const go = button(create.length ? "Import " + plural(create.length, "application") : "Nothing to import", "btn tr-primary", () => runAction(go, line, async () => {
      const res = await api("POST", "/marks/import", data);
      const n = (k) => (Array.isArray(res[k]) ? res[k].length : 0);
      box.textContent = "";
      pick.value = "";
      await reloadApps({keepPage: true});
      reloadAttention();
      return "Imported: " + n("created") + " added, " + n("skipped") + " already tracked, " + n("unknown")
        + " unknown.";
    }));
    go.id = "tr-set-import";
    go.disabled = !create.length;
    box.appendChild(go);
  }

  // ------------------------------------------------------------ first run and tour (TRACKER_SPEC 9)

  let firstRunOpen = false;

  /** Asks for the data folder (default shown) and confirms the Pages URL. */
  function firstRunDialog(opener) {
    if (firstRunOpen) return;
    firstRunOpen = true;
    const s = setupState || {};
    const fixing = Boolean(s.setup_error);      // settings exist, but their folder is unusable
    const dlg = modal(fixing ? "Fix the data folder" : "Welcome: set up the tracker", "tr-firstrun tr-wide");
    dlg.onClose(() => { firstRunOpen = false; });
    const folder = input("text", str(s.data_folder || s.default_data_folder));
    folder.spellcheck = false;
    folder.autocomplete = "off";
    const pages = input("url", str(s.pages_url) || DEFAULT_PAGES_URL);
    pages.spellcheck = false;
    const err = el("p", "tr-error");
    err.setAttribute("role", "alert");
    err.hidden = true;
    if (fixing) {
      dlg.body.appendChild(el("p", "tr-error", "The folder in your settings can't be used: " + str(s.setup_error)));
      dlg.body.appendChild(el("p", "", "Choose the folder again (for example after reconnecting a drive), or"
        + " another one. The tracker does not move or delete anything."));
    } else {
      dlg.body.appendChild(el("p", "", "The tracker keeps your applications on this computer only, in a data"
        + " folder you choose. Each application gets its own folder with the job description and copies of"
        + " your files."));
    }
    dlg.body.append(field("Data folder", folder, "tr-fr-folder"),
                    hint((s.default_data_folder ? "Suggested: " + str(s.default_data_folder) + ". " : "")
                      + "Not inside the semi-jobs repository. A folder in OneDrive or Dropbox lets you"
                      + " read report.html on your phone."),
                    field("Your published job site (confirm or correct)", pages, "tr-fr-pages"),
                    pagesErrorNote(s, "tr-fr-pages-error"),
                    hint("Used by \"Load from my published site\" in Settings."), err);
    const save = async () => {
      const value = folder.value.trim();
      const raw = pages.value.trim();
      const url = raw ? pagesUrl(raw) : "";
      err.hidden = true;
      if (!value) {
        err.textContent = "Enter a folder.";
        err.hidden = false;
        folder.focus();
        return;
      }
      if (raw && !url) {
        err.textContent = "Use a plain https:// address, without a user name or password.";
        err.hidden = false;
        pages.focus();
        return;
      }
      ok.disabled = true;
      try {
        const res = await api("POST", "/settings", {data_folder: value, pages_url: url});
        settingsData = res;
        if (!res.configured) {
          throw new Error("That folder can't be used: " + (str(res.setup_error) || "unknown problem") + ".");
        }
        dlg.close("saved");
        await afterSetup();
        const savedUrl = pagesUrl(res.settings && res.settings.pages_url !== undefined ? res.settings.pages_url : url);
        if (savedUrl !== pagesAtLoad) {
          toast("Saved. Reload the page to load from the new address of your published site.", "info", true);
        }
        if (!fixing) showTour();
      } catch (e) {
        err.textContent = e.message;
        err.hidden = false;
        ok.disabled = false;
      }
    };
    const ok = button(fixing ? "Use this folder" : "Save and continue", "btn tr-primary", save);
    dlg.box.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && e.target && e.target.tagName === "INPUT") {
        e.preventDefault();
        save();
      }
    });
    dlg.foot.append(button("Not now", "btn", () => dlg.close(null)), ok);
    dlg.open(opener);
    folder.focus();
  }

  /** After the data folder changed: reload everything that depends on it. */
  async function afterSetup() {
    try {
      setupState = await api("GET", "/setup-state");
    } catch (e) { /* keep the old state */ }
    needsSetup = Boolean(setupState && setupState.needs_setup);
    if (needsSetup) showSetupNotice();
    else ui.setup.hidden = true;
    if (!needsSetup) {
      await reloadApps({keepPage: true});
      reloadAttention();
    }
    if (current.view === "cvs") loadCvs();
  }

  /** One screen on how the tracker works (shown once after the first-run setup;
   *  Settings > Show the tour shows it again). */
  function showTour(opener) {
    const dlg = modal("How the tracker works", "tr-tour");
    const ul = el("ul", "tr-tour-list");
    for (const [head, text] of [
      ["Jobs:", "every job has a Status menu. Saved keeps the job and fetches its description; Applied"
        + " opens a panel for the description, your CV and notes."],
      ["My applications:", "everything you track, with search, filters and Needs attention (follow-ups"
        + " due, no reply for a while, interviews soon, saved jobs whose posting closed)."],
      ["Details:", "the saved job description, your CV and the status history. Postings disappear; your"
        + " copy stays."],
      ["Add manually:", "for jobs that are not in the list (My applications)."],
      ["CVs:", "each CV file once, with a name you choose and where you used it."],
      ["Settings:", "data folder, statuses, backups, CSV and calendar export, and importing your marks"
        + " from the public site."],
      ["Private:", "everything stays in your data folder on this computer. Quit stops the tracker."],
    ]) {
      const li = el("li");
      li.append(el("strong", "", head), " " + text);
      ul.appendChild(li);
    }
    dlg.body.appendChild(ul);
    const done = button("Got it", "btn tr-primary", () => dlg.close("ok"));
    dlg.foot.appendChild(done);
    dlg.open(opener);
    done.focus();
  }

  // ------------------------------------------------------------ boot

  function preventFileDrop(e) {
    if (!hasFiles(e)) return;
    if (e.type === "drop" && !e.defaultPrevented) {
      toast("Drop files in the Applied panel or in Add file.", "info");
    }
    e.preventDefault();
  }

  /** Starts tracker mode. Does nothing (returns false) without a valid
   *  window.TRACKER or without app.js. */
  function boot(hostArg) {
    const h = hostArg || (typeof SemiJobs !== "undefined" ? SemiJobs : null);
    if (booted) return true;
    if (!h || typeof document === "undefined" || typeof h.trackerConfig !== "function") return false;
    const c = h.trackerConfig(typeof window === "undefined" ? null : window);
    if (!c || !h.isTrackerMode()) return false;
    booted = true;
    cfg = c;
    host = h;
    buildChrome();
    host.attachTracker(ext);
    window.addEventListener("hashchange", route);
    window.addEventListener("popstate", route);
    window.addEventListener("dragover", preventFileDrop);
    window.addEventListener("drop", preventFileDrop);
    const start = routeOf(window.location.hash) || {view: "jobs", id: null};
    showView(start.view, start.id, false);
    loadAll();
    return true;
  }

  return {
    boot, addView, navigate,
    // pure helpers (tests)
    safeHref, parseMarkdown, renderMarkdown, searchTerms, highlightSegments, appendHighlighted,
    appendParts, isApplied, dayOf, sortApps, filterApps, statusCounts, attentionGroups,
    jobSnapshot, extOf, fmtSize, checkFile, guessKind, friendlyError, realDay, isoDate, addDays,
    fmtDay, fmtDateTime, interviewValue, routeOf, plural, ACCEPT, MAX_FILE_BYTES, DEFAULT_STATUSES,
    changedFields, sameJd, parseStatuses, marksPlanSummary, pagesUrl, DEFAULT_PAGES_URL,
  };
})();

if (typeof module === "object" && module.exports) {
  module.exports = SemiTracker;
} else if (typeof document !== "undefined") {
  SemiTracker.boot();
}
