"""SQLite search index over the application folders (TRACKER_SPEC 5.3, 6).

The folders are the source of truth; this index is a cache that can always be
rebuilt from them. It lives in the platformdirs user data dir (settings.index_path),
never in the data folder, so a synced data folder never carries a database.

- FTS5 (unicode61, diacritics removed, prefix match per word) when the SQLite
  build has it; otherwise a LIKE search on case-folded text.
- sync(store): compares each folder's signature (size + mtime of
  application.json and job_description.md) and re-indexes only what changed,
  so edits and deletes made outside the app are picked up on startup.
- rebuild(store): drops everything and indexes again; gives identical results.
- Indexed: company, title, notes, JD text (job_description.md with its
  Markdown backslash escapes removed), contact, and cv_text (extracted CV
  text, keyed by SHA-256; only searched when include_cv=True).

Search results carry snippets as parts [{"text": str, "match": bool}], so the
UI can build <mark> elements with textContent and never inserts HTML.
"""
from __future__ import annotations

import html
import logging
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any, Callable, Iterable

from apptracker.storage import JD_MD, RECORD_FILE, Store

log = logging.getLogger(__name__)

INDEX_SCHEMA = "1"
FIELDS = ("company", "title", "notes", "jd", "contact", "cv_text")
DEFAULT_FIELDS = FIELDS[:-1]
_OPEN, _CLOSE = "\ue000", "\ue001"       # private-use markers, stripped from indexed text
_MAX_TOKENS = 20
_MAX_TEXT = 2_000_000


def fts5_available() -> bool:
    try:
        con = sqlite3.connect(":memory:")
        try:
            con.execute("CREATE VIRTUAL TABLE t USING fts5(a)")
            return True
        finally:
            con.close()
    except sqlite3.Error:
        return False


def query_tokens(q: str) -> list[str]:
    """Words of a search query (letters/digits), lower-cased, de-duplicated.

    lower(), not casefold(): casefold turns 'ß' into 'ss', which the FTS
    tokenizer (and the LIKE fallback) would then no longer find.
    """
    out: list[str] = []
    for t in re.findall(r"\w+", str(q or "").lower()):
        if t not in out:
            out.append(t)
    return out[:_MAX_TOKENS]


def _clean(text: Any) -> str:
    s = "" if text is None else str(text)
    s = s.replace(_OPEN, "").replace(_CLOSE, "")
    s = s.encode("utf-8", errors="replace").decode("utf-8")      # lone surrogates
    return s[:_MAX_TEXT]


def _jd_text(md: str) -> str:
    """job_description.md as plain text for search: the Markdown backslash
    escapes of scraper/jd.py removed, so snippets show "C++ <b> [x]" and not
    "C++ \\<b> \\[x\\]"."""
    try:
        from scraper.jd import unescape_markdown
    except ImportError:                   # tracker extras missing: index it as it is
        return md
    return unescape_markdown(md)


# Markdown marks hidden in JD snippets (display only; the indexed text and the
# matching are unchanged). Line marks keep an FTS "…" in front of them.
_MD_RULE = re.compile(r"^[ \t]*(?:[-*_][ \t]*){3,}$", re.M)
_MD_LINE = re.compile(r"^(…?)[ \t]*(?:#{1,6}[ \t]+|>[ \t]?|(?:[-*+]|\d{1,3}[.)])[ \t]+)", re.M)
_MD_HEADING_TAIL = re.compile(r"[ \t]+#+[ \t]*$", re.M)
_MD_LINK = re.compile(r"\[([^\]\n]*)\]\((?:[^()\s]|\([^()\s]*\))*\)")
_MD_LINK_CUT = re.compile(r"\]\([^()\s]*(?:\)|(?=…?$))", re.M)   # URL cut by the snippet window
_MD_STRONG = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")
_MD_EM_STAR = re.compile(r"(?<![\w*])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![\w*])")
_MD_EM_UNDER = re.compile(r"(?<![\w_])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![\w_])")


def md_plain(text: str) -> str:
    """Markdown heading, list, quote, rule, link and emphasis marks removed;
    line breaks kept. For snippets only ("### Qualifications" -> "Qualifications",
    "- **Support** tools" -> "Support tools"); snake_case and 2*3 stay as they are."""
    s = _MD_RULE.sub("", text)
    for _ in range(2):                        # "> - item": a quote holding a list
        s = _MD_LINE.sub(r"\1", s)
    s = _MD_HEADING_TAIL.sub("", s)
    s = _MD_LINK.sub(r"\1", s)
    s = _MD_LINK_CUT.sub("", s)
    s = _MD_STRONG.sub(r"\2", s)
    s = _MD_EM_STAR.sub(r"\1", s)
    s = _MD_EM_UNDER.sub(r"\1", s)
    return s.replace("**", "")                # half of a pair cut off by the snippet window


def _jd_snippet(marked: str) -> str:
    """A marked JD snippet without Markdown marks, whitespace collapsed. A match
    inside a hidden link URL disappears with it; if no match would be left, or
    the markers would no longer pair up, the snippet is kept as it was."""
    plain = md_plain(marked)
    markers = "".join(ch for ch in plain if ch in (_OPEN, _CLOSE))
    if not re.fullmatch(f"(?:{_OPEN}{_CLOSE})+", markers):
        plain = marked
    return re.sub(r"\s+", " ", plain).strip()


def _parts(marked: str) -> list[dict]:
    """'a \ue000b\ue001 c' -> [{"text": "a ", "match": False}, {"text": "b", "match": True}, ...]."""
    parts: list[dict] = []
    for i, chunk in enumerate(re.split(f"[{_OPEN}{_CLOSE}]", marked)):
        if chunk:
            parts.append({"text": chunk, "match": i % 2 == 1})
    return parts


def snippet_html(parts: list[dict]) -> str:
    """Escaped HTML for a snippet (for report.html); matches wrapped in <mark>."""
    return "".join(f"<mark>{html.escape(p['text'])}</mark>" if p["match"] else html.escape(p["text"])
                   for p in parts)


def _py_snippet(text: str, tokens: list[str], width: int = 160) -> str | None:
    """Marked snippet around the first case-insensitive match, or None."""
    pats = [re.compile(re.escape(t), re.IGNORECASE) for t in tokens]
    hits = [m for p in pats for m in p.finditer(text)]
    if not hits:
        return None
    first = min(h.start() for h in hits)
    start = max(0, first - width // 3)
    end = min(len(text), start + width)
    window = text[start:end]
    spans = sorted((m.start(), m.end()) for p in pats for m in p.finditer(window))
    out, pos = [], 0
    for a, b in spans:
        if a < pos:
            continue
        out += [window[pos:a], _OPEN, window[a:b], _CLOSE]
        pos = b
    out.append(window[pos:])
    s = "".join(out)
    s = re.sub(r"\s+", " ", s)
    return ("…" if start > 0 else "") + s + ("…" if end < len(text) else "")


def folder_signature(folder: Path) -> str:
    parts = []
    for name in (RECORD_FILE, JD_MD):
        try:
            st = (folder / name).stat()
            parts.append(f"{name}:{st.st_size}:{st.st_mtime_ns}")
        except OSError:
            parts.append(f"{name}:-")
    return "|".join(parts)


class Index:
    def __init__(self, db_path: str | Path, *, use_fts: bool | None = None,
                 cv_text_fn: Callable[[Path], str | None] | None = None):
        """use_fts=None: FTS5 if available. cv_text_fn(path) extracts CV text
        (apptracker.cvtext); its results are cached by SHA-256."""
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fts = fts5_available() if use_fts is None else bool(use_fts and fts5_available())
        self.cv_text_fn = cv_text_fn
        self._lock = threading.RLock()
        try:
            self._con = self._open()
        except sqlite3.DatabaseError as e:          # corrupt file: it is only a cache
            log.warning("search index unreadable (%s); recreating", e)
            for suffix in ("", "-wal", "-shm", "-journal"):
                Path(str(self.path) + suffix).unlink(missing_ok=True)
            self._con = self._open()

    # ------------------------------------------------------------ schema

    def _open(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.path), check_same_thread=False)
        try:
            return self._init_schema(con)
        except BaseException:
            con.close()
            raise

    def _init_schema(self, con: sqlite3.Connection) -> sqlite3.Connection:
        con.create_function("cf", 1, lambda s: s.lower() if isinstance(s, str) else s,
                            deterministic=True)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        mode = "fts5" if self.fts else "like"
        row = con.execute("SELECT value FROM meta WHERE key='schema'").fetchone()
        row_mode = con.execute("SELECT value FROM meta WHERE key='mode'").fetchone()
        if not row or row[0] != INDEX_SCHEMA or not row_mode or row_mode[0] != mode:
            con.execute("DROP TABLE IF EXISTS docs")
            con.execute("DROP TABLE IF EXISTS docs_fts")
            con.execute("DELETE FROM meta WHERE key IN ('data_folder')")
        cols = ", ".join(f"{f} TEXT NOT NULL DEFAULT ''" for f in FIELDS)
        con.execute(f"CREATE TABLE IF NOT EXISTS docs (id TEXT PRIMARY KEY, folder TEXT, "
                    f"sig TEXT, {cols})")
        con.execute("CREATE TABLE IF NOT EXISTS cv_cache (sha256 TEXT PRIMARY KEY, text TEXT)")
        if self.fts:
            con.execute("CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5("
                        f"id UNINDEXED, {', '.join(FIELDS)}, "
                        "tokenize = 'unicode61 remove_diacritics 2')")
        con.execute("INSERT OR REPLACE INTO meta VALUES ('schema', ?)", (INDEX_SCHEMA,))
        con.execute("INSERT OR REPLACE INTO meta VALUES ('mode', ?)", (mode,))
        con.commit()
        return con

    def close(self) -> None:
        with self._lock:
            self._con.close()

    def __enter__(self) -> "Index":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ------------------------------------------------------------ writing

    def set_cv_text(self, sha256: str, text: str | None) -> None:
        """Cache extracted CV text (from cvtext) so search can use it later."""
        with self._lock:
            self._con.execute("INSERT OR REPLACE INTO cv_cache VALUES (?, ?)",
                              (sha256.lower(), _clean(text or "")))
            self._con.commit()

    def _cv_text(self, folder: Path, rec: dict) -> str:
        texts = []
        for f in rec.get("files") or []:
            sha = (f.get("sha256") or "").lower()
            if f.get("kind") != "cv" or not sha:
                continue
            row = self._con.execute("SELECT text FROM cv_cache WHERE sha256=?", (sha,)).fetchone()
            if row is None and self.cv_text_fn is not None:
                path = folder / str(f.get("file"))
                text = ""
                if path.parent == folder and path.is_file():
                    try:
                        text = self.cv_text_fn(path) or ""
                    except Exception as e:            # extraction is best effort
                        log.info("no CV text for %s: %s", path.name, e)
                self._con.execute("INSERT OR REPLACE INTO cv_cache VALUES (?, ?)",
                                  (sha, _clean(text)))
                row = (text,)
            if row and row[0] and row[0] not in texts:
                texts.append(row[0])
        return "\n\n".join(texts)

    def _upsert(self, folder: Path, rec: dict, sig: str) -> None:
        snap = rec.get("job_snapshot") or {}
        jd = ""
        try:
            jd = (folder / JD_MD).read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            pass
        values = {
            "company": _clean(snap.get("company")), "title": _clean(snap.get("title")),
            "notes": _clean(rec.get("notes")), "jd": _clean(_jd_text(jd)),
            "contact": _clean(rec.get("contact")), "cv_text": _clean(self._cv_text(folder, rec)),
        }
        row = (rec["id"], str(folder), sig, *(values[f] for f in FIELDS))
        self._con.execute(f"INSERT OR REPLACE INTO docs (id, folder, sig, {', '.join(FIELDS)}) "
                          f"VALUES ({', '.join('?' * len(row))})", row)
        if self.fts:
            self._con.execute("DELETE FROM docs_fts WHERE id=?", (rec["id"],))
            self._con.execute(f"INSERT INTO docs_fts (id, {', '.join(FIELDS)}) "
                              f"VALUES ({', '.join('?' * (len(FIELDS) + 1))})",
                              (rec["id"], *(values[f] for f in FIELDS)))

    def _delete(self, app_id: str) -> None:
        self._con.execute("DELETE FROM docs WHERE id=?", (app_id,))
        if self.fts:
            self._con.execute("DELETE FROM docs_fts WHERE id=?", (app_id,))

    def index_one(self, store: Store, app_id: str) -> None:
        """Re-index one application right after the app changed it."""
        with self._lock:
            folder = store.folder_of(app_id)
            rec = store.load(app_id)
            self._upsert(folder, rec, folder_signature(folder))
            self._con.commit()

    def remove(self, app_id: str) -> None:
        with self._lock:
            self._delete(app_id)
            self._con.commit()

    def sync(self, store: Store) -> dict:
        """Bring the index in line with the folders. Returns counts."""
        counts = {"added": 0, "updated": 0, "removed": 0, "unchanged": 0, "errors": 0}
        with self._lock:
            root = str(store.root)
            row = self._con.execute("SELECT value FROM meta WHERE key='data_folder'").fetchone()
            if not row or row[0] != root:           # data folder moved: start over
                self._clear()
                self._con.execute("INSERT OR REPLACE INTO meta VALUES ('data_folder', ?)", (root,))
            known = {r[0]: (r[1], r[2]) for r in
                     self._con.execute("SELECT id, folder, sig FROM docs")}
            good, bad = store.scan()
            counts["errors"] = len(bad)
            present = set()
            try:
                for folder, rec in good:
                    present.add(rec["id"])
                    sig = folder_signature(folder)
                    old = known.get(rec["id"])
                    if old == (str(folder), sig):
                        counts["unchanged"] += 1
                        continue
                    self._upsert(folder, rec, sig)
                    counts["updated" if old else "added"] += 1
                for app_id in set(known) - present:
                    self._delete(app_id)
                    counts["removed"] += 1
                self._con.commit()
            except BaseException:
                self._con.rollback()
                raise
        return counts

    def _clear(self) -> None:
        self._con.execute("DELETE FROM docs")
        if self.fts:
            self._con.execute("DELETE FROM docs_fts")

    def rebuild(self, store: Store, *, clear_cv_cache: bool = False) -> dict:
        """Drop the index and build it again from the folders."""
        with self._lock:
            self._clear()
            if clear_cv_cache:
                self._con.execute("DELETE FROM cv_cache")
            self._con.execute("DELETE FROM meta WHERE key='data_folder'")
            self._con.commit()
            return self.sync(store)

    # ------------------------------------------------------------ search

    def count(self) -> int:
        with self._lock:
            return self._con.execute("SELECT COUNT(*) FROM docs").fetchone()[0]

    def search(self, q: str, *, limit: int = 50, include_cv: bool = False) -> list[dict]:
        """[{"id", "fields": [matched field names], "snippets": [{"field", "parts"}]}].

        Every word must match (prefix match with FTS5, substring with LIKE),
        in any of company, title, notes, jd, contact (and cv_text if asked).
        """
        tokens = query_tokens(q)
        if not tokens:
            return []
        fields = FIELDS if include_cv else DEFAULT_FIELDS
        limit = max(1, min(int(limit), 500))
        with self._lock:
            if self.fts:
                return self._search_fts(tokens, fields, limit)
            return self._search_like(tokens, fields, limit)

    def _search_fts(self, tokens: list[str], fields: Iterable[str], limit: int) -> list[dict]:
        fields = list(fields)
        expr = "{%s} : (%s)" % (" ".join(fields), " AND ".join(f'"{t}"*' for t in tokens))
        snips = ", ".join(
            f"snippet(docs_fts, {FIELDS.index(f) + 1}, '{_OPEN}', '{_CLOSE}', '…', 16)"
            for f in fields)
        try:
            rows = self._con.execute(
                f"SELECT id, {snips} FROM docs_fts WHERE docs_fts MATCH ? "
                f"ORDER BY bm25(docs_fts), id LIMIT ?", (expr, limit)).fetchall()
        except sqlite3.OperationalError as e:
            log.info("FTS query failed (%s); using LIKE", e)
            return self._search_like(tokens, fields, limit)
        out = []
        for row in rows:
            snippets = [{"field": f, "parts": _parts(_jd_snippet(s) if f == "jd" else s)}
                        for f, s in zip(fields, row[1:]) if s and _OPEN in s]
            out.append({"id": row[0], "fields": [s["field"] for s in snippets],
                        "snippets": snippets})
        return out

    def _search_like(self, tokens: list[str], fields: Iterable[str], limit: int) -> list[dict]:
        fields = list(fields)
        where, args = [], []
        for t in tokens:
            pat = "%" + t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(" + " OR ".join(f"cf({f}) LIKE ? ESCAPE '\\'" for f in fields) + ")")
            args += [pat] * len(fields)
        rows = self._con.execute(
            f"SELECT id, {', '.join(fields)} FROM docs WHERE {' AND '.join(where)} ORDER BY id",
            args).fetchall()
        scored = []
        for row in rows:
            snippets = []
            hits = 0
            for f, text in zip(fields, row[1:]):
                s = _py_snippet(text or "", tokens)
                if s and f == "jd":
                    s = _py_snippet(md_plain(text), tokens) or s
                if s:
                    snippets.append({"field": f, "parts": _parts(s)})
                    hits += sum(len(re.findall(re.escape(t), text.lower())) for t in tokens)
            scored.append((-hits, row[0], {"id": row[0], "fields": [s["field"] for s in snippets],
                                           "snippets": snippets}))
        scored.sort(key=lambda x: (x[0], x[1]))
        return [x[2] for x in scored[:limit]]
