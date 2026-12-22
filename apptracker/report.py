"""Read-only applications report for the phone (TRACKER_SPEC 9.1).

    generate(store, ...) -> {"path": Path, "written": bool}

Writes <data folder>/report.html, one self-contained file that a sync client
(OneDrive, Dropbox, Google Drive) can show on a phone:

- inline CSS only: no <script>, no stylesheet/image/font/frame loads, and a
  CSP meta tag (default-src 'none') as a backstop; the only external URLs are
  the postings' own http(s) links in <a href>, which load nothing by themselves;
- every piece of text is HTML-escaped, JD text included (the saved Markdown is
  shown as plain text: jd.unescape_markdown, then escaped); JDs are in
  <details> blocks; notes and contacts are not shown;
- no CV contents, only the CV's display name (Settings name or file name);
- Needs attention first, then the applications grouped by status.

The file is rewritten atomically, and only when its content changed (a hash
of the content is kept in a trailing comment), so a startup or an unchanged
save does not make the sync client upload it again.

Debouncer coalesces the "something changed" calls of the API into one write.
"""
from __future__ import annotations

import hashlib
import html
import logging
import os
import re
import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlsplit

from apptracker import attention
from apptracker.storage import Store, atomic_write_text, parse_day

log = logging.getLogger(__name__)

REPORT_FILE = "report.html"
MAX_JD_CHARS = 200_000
_HASH_RE = re.compile(r"<!-- report-sha256: ([0-9a-f]{64}) -->")
_TIME_SLOT = "\ue010generated\ue011"
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")

STATUS_CLASS = {"Saved": "saved", "Applied": "applied", "Assessment": "assessment",
                "Interview": "interview", "Offer": "offer", "Rejected": "rejected",
                "Withdrawn": "withdrawn", "No response": "noresponse"}
KIND_LABEL = {"interview_soon": "Interview", "follow_up_due": "Follow-up",
              "stale": "No reply yet", "saved_posting_closed": "Posting closed"}

CSS = """
:root{color-scheme:light dark;--fg:#1d232b;--muted:#5b6672;--bg:#fff;--card:#f5f7fa;
--line:#d8dee6;--accent:#0b5cad;--warn:#8a4b00;--warnbg:#fff4e0}
@media (prefers-color-scheme:dark){:root{--fg:#e6e9ee;--muted:#a3adb8;--bg:#14181d;
--card:#1d232b;--line:#333c47;--accent:#7cb6ff;--warn:#ffcf8a;--warnbg:#3a2c14}}
*{box-sizing:border-box}
body{margin:0;padding:12px;font:16px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
color:var(--fg);background:var(--bg);max-width:860px;margin-inline:auto}
h1{font-size:1.4rem;margin:.2rem 0}h2{font-size:1.15rem;margin:1.4rem 0 .5rem;
border-bottom:1px solid var(--line);padding-bottom:.2rem}h3{font-size:1rem;margin:0 0 .25rem}
.muted{color:var(--muted);font-size:.9rem}
.counts,.nav{display:flex;flex-wrap:wrap;gap:.4rem;padding:0;margin:.5rem 0;list-style:none}
.counts li{background:var(--card);border:1px solid var(--line);border-radius:999px;padding:.1rem .6rem;font-size:.9rem}
a{color:var(--accent)}
.attention{background:var(--warnbg);border:1px solid var(--line);border-radius:8px;padding:.5rem .8rem}
.attention ul{margin:.3rem 0;padding-left:1.1rem}.attention li{margin:.25rem 0}
.kind{font-weight:600;color:var(--warn)}
.app{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:.6rem .8rem;margin:.6rem 0}
.meta{margin:.15rem 0;font-size:.92rem}
.chip{display:inline-block;border-radius:999px;padding:0 .5rem;font-size:.8rem;font-weight:600;
border:1px solid var(--line)}
.s-saved{background:#e8eef7;color:#24456e}.s-applied{background:#dcecff;color:#0b3d7a}
.s-assessment{background:#efe3ff;color:#4b2a7a}.s-interview{background:#dff5e3;color:#1d5e2c}
.s-offer{background:#c9f0d2;color:#0f4d1f}.s-rejected{background:#fbe2e2;color:#7a1f1f}
.s-withdrawn,.s-noresponse,.s-other{background:#ececec;color:#444}
.closed{background:#fbe2e2;color:#7a1f1f}
details{margin-top:.35rem}summary{cursor:pointer;color:var(--accent)}
.jd{white-space:pre-wrap;overflow-wrap:anywhere;font-size:.9rem;border-left:3px solid var(--line);
padding:.3rem .6rem;margin-top:.3rem}
"""


def esc(value: Any) -> str:
    """HTML-escaped text (quotes too), without control characters or lone surrogates."""
    s = "" if value is None else str(value)
    s = s.encode("utf-8", "replace").decode("utf-8", "replace")
    return html.escape(_CTRL_RE.sub("", s), quote=True)


def safe_url(url: Any) -> str | None:
    """The URL if it is an absolute http(s) link, else None."""
    if not isinstance(url, str):
        return None
    u = url.strip()
    try:
        parts = urlsplit(u)
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return None
    if any(c in u for c in "\x00\r\n\t<>\"' "):
        return None
    return u


def _status_class(status: Any) -> str:
    return "s-" + STATUS_CLASS.get(str(status), "other")


def _first_saved(rec: dict) -> str | None:
    for entry in rec.get("status_history") or []:
        if entry.get("status") == "Saved":
            d = parse_day(entry.get("at"))
            return d.isoformat() if d else None
    return None


def _last_change(rec: dict) -> str | None:
    hist = rec.get("status_history") or []
    if hist:
        d = parse_day(hist[-1].get("at"))
        return d.isoformat() if d else None
    return None


def cv_display_names(rec: dict, cv_names: dict[str, str]) -> list[str]:
    out = []
    for f in rec.get("files") or []:
        if f.get("kind") != "cv":
            continue
        name = cv_names.get(str(f.get("sha256") or "").lower()) or f.get("original_name") \
            or f.get("file")
        if name and name not in out:
            out.append(str(name))
    return out


def _sort_key(rec: dict) -> tuple:
    return (rec.get("date_applied") or "", rec.get("created_at") or "", rec.get("id") or "")


def _app_html(rec: dict, jd_text: str | None, closed: dict | None, cv_names: dict) -> str:
    snap = rec.get("job_snapshot") or {}
    company = snap.get("company") or "(no company)"
    title = snap.get("title") or "(no title)"
    status = rec.get("status") or ""
    parts = [f'<article class="app" id="app-{esc(rec.get("id"))}">',
             f"<h3>{esc(company)} &middot; {esc(title)}</h3>"]
    meta = [f'<span class="chip {_status_class(status)}">{esc(status)}</span>']
    if closed is not None:
        on = closed.get("closed_on") or rec.get("posting_closed_on")
        meta.append(f'<span class="chip closed">Posting closed{" " + esc(on) if on else ""}</span>')
    parts.append(f'<p class="meta">{" ".join(meta)}</p>')
    dates = []
    saved = _first_saved(rec)
    if saved:
        dates.append(f"Saved {esc(saved)}")
    if rec.get("date_applied"):
        dates.append(f"Applied {esc(rec['date_applied'])}")
    last = _last_change(rec)
    if last:
        dates.append(f"Last change {esc(last)}")
    if rec.get("follow_up"):
        dates.append(f"Follow-up {esc(rec['follow_up'])}")
    for iv in attention.interview_times(rec):
        dates.append(f"Interview {esc(iv[:16].replace('T', ' '))}")
    if snap.get("location"):
        dates.append(esc(snap["location"]))
    if dates:
        parts.append(f'<p class="meta">{" &middot; ".join(dates)}</p>')
    names = cv_display_names(rec, cv_names)
    if names:
        parts.append(f'<p class="meta">CV: {esc(", ".join(names))}</p>')
    url = safe_url(snap.get("url"))
    if url:
        parts.append(f'<p class="meta"><a href="{esc(url)}" rel="noopener noreferrer">'
                     f"Open the posting</a></p>")
    if jd_text and jd_text.strip():
        text = jd_text
        note = ""
        if len(text) > MAX_JD_CHARS:
            text, note = text[:MAX_JD_CHARS], " (shortened)"
        parts.append(f"<details><summary>Job description{note}</summary>"
                     f'<div class="jd">{esc(text)}</div></details>')
    else:
        parts.append('<p class="meta muted">No job description saved.</p>')
    parts.append("</article>")
    return "\n".join(parts)


def build_html(records: Iterable[dict], *, jd_texts: dict[str, str | None],
               attention_items: list[dict], statuses: Iterable[str],
               cv_names: dict[str, str] | None = None,
               closed_states: dict[str, dict | None] | None = None,
               generated: datetime | None = None) -> tuple[str, str]:
    """(html, content hash). Pure; the hash ignores the generated time."""
    recs = sorted(records, key=_sort_key, reverse=True)
    cv_names = cv_names or {}
    closed_states = closed_states or {}
    order = list(dict.fromkeys(list(statuses) + [r.get("status") or "" for r in recs]))
    groups: dict[str, list[dict]] = {s: [] for s in order}
    for r in recs:
        groups[r.get("status") or ""].append(r)

    out = ["<!doctype html>", '<html lang="en">', "<head>", '<meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width, initial-scale=1">',
           '<meta name="color-scheme" content="light dark">',
           "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; "
           "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">",
           '<meta name="referrer" content="no-referrer">',
           '<meta name="robots" content="noindex, nofollow">',
           "<title>Job applications</title>", f"<style>{CSS}</style>", "</head>", "<body>",
           "<header>", "<h1>Job applications</h1>",
           f'<p class="muted">Read-only copy written by the tracker on the laptop. '
           f"Last updated {_TIME_SLOT}. {len(recs)} application"
           f"{'s' if len(recs) != 1 else ''}.</p>"]
    counts = [(s, len(groups[s])) for s in order if groups[s]]
    if counts:
        out.append('<ul class="counts">' + "".join(
            f'<li><a href="#status-{i}">{esc(s)}</a> <b>{n}</b></li>'
            for i, (s, n) in enumerate(counts)) + "</ul>")
    out.append("</header>")

    out.append('<section class="attention" aria-labelledby="attention-h">')
    out.append(f'<h2 id="attention-h">Needs attention ({len(attention_items)})</h2>')
    if attention_items:
        out.append("<ul>")
        for it in attention_items:
            label = KIND_LABEL.get(it.get("kind"), "Note")
            who = " · ".join(x for x in (it.get("company"), it.get("title")) if x) or "Application"
            out.append(f'<li><span class="kind">{esc(label)}</span> '
                       f'<a href="#app-{esc(it.get("id"))}">{esc(who)}</a>: '
                       f'{esc(it.get("message"))}</li>')
        out.append("</ul>")
    else:
        out.append('<p class="muted">Nothing needs attention.</p>')
    out.append("</section>")

    if not recs:
        out.append('<p class="muted">No applications yet.</p>')
    for i, (status, _n) in enumerate(counts):
        out.append(f'<section aria-labelledby="status-{i}">')
        out.append(f'<h2 id="status-{i}">{esc(status or "(no status)")} ({len(groups[status])})</h2>')
        for r in groups[status]:
            out.append(_app_html(r, jd_texts.get(r.get("id")), closed_states.get(r.get("id")),
                                 cv_names))
        out.append("</section>")
    out += ["</body>", "</html>"]
    body = "\n".join(out) + "\n"
    digest = hashlib.sha256(body.encode("utf-8", "replace")).hexdigest()
    when = (generated or datetime.now()).strftime("%Y-%m-%d %H:%M")
    return body.replace(_TIME_SLOT, esc(when)) + f"<!-- report-sha256: {digest} -->\n", digest


def write_if_changed(path: Path, text: str, digest: str) -> bool:
    """Atomic write unless the file already holds this content. True if written."""
    try:
        old = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        old = ""
    m = _HASH_RE.search(old[-200:]) if old else None
    if m and m.group(1) == digest:
        return False
    atomic_write_text(path, text)
    try:
        os.chmod(path, 0o644)            # mkstemp makes 0600 files; the sync app reads it
    except OSError:
        pass
    return True


def generate(store: Store, *, statuses: Iterable[str], cv_names: dict[str, str] | None,
             stale_days: int, jobs_index: dict | None, closed_index: dict | None,
             now: datetime, records: list[dict] | None = None) -> dict:
    """Build and write <data folder>/report.html. -> {"path", "written"}."""
    from scraper.jd import unescape_markdown
    recs = store.list_all() if records is None else records
    jd_texts = {}
    for r in recs:
        try:
            md = store.read_jd(r["id"])
            # The report shows plain text (HTML-escaped below), not rendered Markdown.
            jd_texts[r["id"]] = unescape_markdown(md) if md is not None else None
        except Exception as e:                   # one unreadable JD never stops the report
            log.info("report: no JD for %s: %s", r.get("id"), e)
            jd_texts[r["id"]] = None
    today = now.date() if isinstance(now, datetime) else date.today()
    items = attention.needs_attention(recs, today, jobs_index, closed_index, stale_days)
    closed = {r["id"]: attention.posting_closed(r, jobs_index, closed_index) for r in recs}
    for r in recs:                                # the stored date counts when the job lists are gone
        if closed[r["id"]] is None and r.get("posting_closed_on") and not jobs_index:
            closed[r["id"]] = {"closed_on": r["posting_closed_on"]}
    text, digest = build_html(recs, jd_texts=jd_texts, attention_items=items, statuses=statuses,
                              cv_names=cv_names, closed_states=closed, generated=now)
    path = store.root / REPORT_FILE
    written = write_if_changed(path, text, digest)
    return {"path": path, "written": written}


class Debouncer:
    """Run `fn` once, `delay` seconds after the first of a burst of schedule() calls.

    delay <= 0 runs synchronously (tests). flush() runs a pending call now.
    Errors in fn are logged, never raised to the caller.
    """

    def __init__(self, fn: Callable[[], Any], delay: float = 1.0):
        self.fn = fn
        self.delay = delay
        self._lock = threading.Lock()
        self._run_lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._pending = False

    def schedule(self) -> None:
        if self.delay <= 0:
            with self._lock:
                self._pending = True
            self._run()
            return
        with self._lock:
            self._pending = True
            if self._timer is None:
                self._timer = threading.Timer(self.delay, self._fire)
                self._timer.daemon = True
                self._timer.start()

    def _fire(self) -> None:
        with self._lock:
            self._timer = None
        self._run()

    def _run(self) -> None:
        with self._run_lock:
            with self._lock:
                if not self._pending:
                    return
                self._pending = False
            try:
                self.fn()
            except Exception:
                log.exception("report.html could not be written")

    def flush(self) -> None:
        with self._lock:
            timer, self._timer = self._timer, None
        if timer is not None:
            timer.cancel()
        self._run()

    def cancel(self) -> None:
        with self._lock:
            timer, self._timer = self._timer, None
            self._pending = False
        if timer is not None:
            timer.cancel()
