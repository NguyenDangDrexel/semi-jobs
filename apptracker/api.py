"""Local tracker server: FastAPI app on 127.0.0.1 (TRACKER_SPEC 4, 5, 8, 9, 12).

It serves the public site/ unchanged, except that index.html gets

    <script nonce="...">window.TRACKER = {"token": "...", "apiBase": "/api"};</script>

right before app.js (that object turns tracker mode on), plus a private JSON
API under /api/. data/jobs.json, closed.json, status.json and feed.xml are
served read-only from settings.jobs_dir() (the main checkout's site/data).
Nothing is ever written under site/, state/ or the repo.

Security (section 8), applied by GuardMiddleware to every request:
- Host must be 127.0.0.1:<port> or localhost:<port> (DNS rebinding) -> else 403.
- Any method other than GET/HEAD with an Origin header must come from
  http://127.0.0.1:<port> or http://localhost:<port> -> else 403.
- Every /api/ request (GETs too: they return personal data) and every
  non-GET request needs the header X-Tracker-Token = the per-launch token.
  It is never read from a URL or a cookie. File downloads therefore go through
  fetch() + Blob (an <iframe src> cannot send the header).
- /api/ responses: Cache-Control: no-store, CSP "default-src 'none'; sandbox",
  nosniff. Every response: nosniff, X-Frame-Options DENY, no-referrer,
  Cross-Origin-Resource-Policy same-origin. index.html: no-store and a CSP
  whose only inline script is the injected config (nonce).
- Uploads: the body is read into memory with a hard cap while it streams in
  (the file may be at most 20 MB); nothing is written before the size,
  extension and magic bytes are checked. Files are served or opened only when
  listed in the record's `files` and resolved inside their own application
  folder: PDFs as application/pdf inline, everything else as an
  application/octet-stream attachment. job_description.html (raw feed HTML) is
  never served; the API only ever returns the JD Markdown as JSON text.
- Posting links are accepted and returned only when they are http(s).

Routes (JSON unless noted; {id} = application id, {name} = a file name from
the record's `files[].file`, URL-encoded). Errors: {"error": msg, ...} with
400 bad input, 403 guard (code bad_host / bad_origin / bad_token), 404 unknown,
409 duplicate (with app_id) / setup_required / file_in_use ("close the file
and try again"), 413 too large, 415 file type.

  GET  /                          index.html with the injected config
  GET  /<name>.js|.css|...        site/ files (read-only)
  GET  /data/<file>               jobs.json, closed.json, status.json, feed.xml
  GET  /api/setup-state           {configured, needs_setup, setup_error, pages_url_error,
                                   data_folder,
                                   default_data_folder, pages_url, jobs_dir, jobs_loaded}
  GET  /api/settings              {configured, setup_error, pages_url_error,
                                   settings{data_folder, pages_url,
                                   statuses, stale_days, jobs_data_dir, cv_names},
                                   data_folder_override, default_data_folder, jobs_dir,
                                   jobs_loaded, jobs_count, closed_count, index_mode}
  PUT|POST /api/settings          {data_folder?, pages_url?, statuses?, stale_days?,
                                   jobs_data_dir?} -> same as GET (first run: POST).
                                   A new data_folder is only switched to, never moved
                                   into: 400 code paths_too_long {count, longest} when
                                   names under the current or the new folder's
                                   applications/, trash/, backups/ would exceed 259
                                   UTF-16 units there (storage.check_move_target).
                                   The folder is made only on the first save or when
                                   data_folder is sent; on a later failure the empty
                                   folders made are removed (code save_failed)
  pages_url_error (setup-state, settings): null, or why the stored Pages URL (an older
  settings file) was ignored; pages_url is then "" (CSP 'self' only). A set-up data
  folder that is gone gives setup_error "The data folder ... is missing. ..." and is
  never recreated (settings data_folder_ready); it is retried on the next request.
  GET  /api/applications          {applications: [view], counts{status: n}, statuses,
                                   jobs_loaded}
  POST /api/applications          {job_id, status?="Saved", fetch_jd?=true,
                                   jd?{markdown|text}, fields?{date_applied, notes,
                                   contact, follow_up}, note?, interview_at?, job?{...}}
                                   -> 201 {application, jd}. interview_at (only with
                                   status Interview, YYYY-MM-DDTHH:MM) goes on the one
                                   creating history entry
  POST /api/applications/manual   {company, title, url?, location?, status?="Applied",
                                   jd?{markdown|text}, fields?, note?}
                                   -> 201 {application, jd}
  GET  /api/applications/{id}     view + {jd_markdown, jd_text, jd_html_saved}
  PATCH /api/applications/{id}    {contact?, notes?, follow_up?, date_applied?,
                                   job_snapshot?{company, title, location, url, ...}}
  DELETE /api/applications/{id}   moves the folder to trash/ -> {ok, trashed_to}
  POST /api/applications/{id}/status   {status, note?, interview_at?, jd?{markdown|text},
                                        fields?} -> {application}
  POST /api/applications/{id}/snooze   {days?=7} -> {application}
  POST /api/applications/{id}/link-job {job_id} -> {application}   (repost)
  PUT  /api/applications/{id}/jd       {markdown} | {text} -> {application}
  POST /api/applications/{id}/jd/fetch {save?=true} -> {jd, application}
  POST /api/applications/{id}/files    multipart: file, kind=cv|cover_letter|other
                                       -> 201 {file, sha256, duplicate, cv_text,
                                          application}
  GET  /api/applications/{id}/files/{name}           the file (bytes)
  GET  /api/applications/{id}/files/{name}/preview   {available, kind, blocks?, reason?}
  DELETE /api/applications/{id}/files/{name}         -> {application} (file to trash/)
  POST /api/applications/{id}/files/{name}/open      opens it in its default app
  POST /api/applications/{id}/open-folder            opens the folder (Explorer/Finder)
  POST /api/open-data-folder
  POST /api/jd/preview            {job_id, job?} -> jd (fetch without creating a record)
  POST /api/cv/check              multipart: file, app_id? -> {sha256, size, duplicate}
                                  (same-CV message on drop; nothing is saved)
  GET  /api/search?q=&limit=50     -> {query, mode, results: [{id, fields,
                                  snippets[{field, parts[{text, match}]}], company, title,
                                  status, date_applied, job_id}]}
  GET  /api/attention             {items: [{kind, id, job_id, company, title, status, date,
                                  message, actions}]}
  GET  /api/cvs                   {cvs: [{sha256, name, display_name, first_used,
                                  last_used, count, uses[...], preview{app_id, file}}]}
  PUT  /api/cvs/{sha256}/name     {name} -> {sha256, name}
  POST /api/marks/plan            body = the exported marks file -> {create, skip, unknown,
                                  jobs_loaded}
  POST /api/marks/import          body = the exported marks file -> {created, skipped,
                                  unknown}
  POST /api/backup                -> {file, path, size, kept, deleted}
  GET  /api/export/csv?include_jd=0|1   text/csv (UTF-8 with BOM), attachment
  POST /api/export/ics            writes <data folder>/calendar.ics -> {file, path, events}
  POST /api/index/rebuild         -> {counts}
  POST /api/quit                  stops the server after answering

Application view = application.json fields (id, job_id, source, job_snapshot,
status, status_history, date_applied, jd{file, fetched_from, fetched_at,
edited, missing}, files[{kind, file, original_name, sha256, size, added_at}],
contact, follow_up, notes, snooze_until, posting_closed_on, job_links, ...)
plus folder, posting_closed (bool), repost[{job_id, company, title, location,
url, posted, score}], cv{file, original_name, sha256, name} | null, last_change.
Posting links (job_snapshot.url, repost url) are http(s) or null.

`jd` results: {"ok": true, "source": platform, "markdown": md, "text": plain,
"fetched_at": iso} or {"ok": false, "paste": true, "reason": text,
"platform": str|null}. The original feed HTML is kept on disk only.

JD text: job_description.md holds Markdown with scraper/jd.py's escapes
(render it with HTML and images off). jd_text / text are the same JD as plain
text (jd.unescape_markdown) for Copy. JD text sent by the page is either
{"markdown": md} (e.g. the fetched JD after edits) or {"text": plain} (a
paste); Markdown that could carry HTML, an image or an unsafe link is stored
as escaped plain text instead.

`duplicate`: null or {count, name, message: "Same CV as used for N other
applications (name)", uses[...]}. `cv_text` (CV uploads only, else null):
{"indexed": bool, "note": ""} - the CV text is stored in the local search index
only; note says why it could not be read (the file is saved anyway). Searching
CV text is not exposed (/api/search has no include_cv; that is T6, ask the
user first). There is no JD-CV keyword match (dropped 2026-12-22, TRACKER_SPEC
5.2).

Any error no handler expects (e.g. an OSError from a file another program
holds) is logged with its traceback and answered as 500 {"error": a generic
message, "code": "internal"} with the usual security headers; exception text
is never sent.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import stat as stat_module
import subprocess
import sys
import tempfile
import threading
import zipfile
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from apptracker import attention, cvtext, report
from apptracker import settings as st
from apptracker import storage
from apptracker.index import Index
from apptracker.storage import (ALLOWED_EXTENSIONS, FILE_KINDS, MAX_UPLOAD_BYTES, SNIFF_BYTES,
                                DuplicateApplication, FileInUse, NotFound, Store, TrackerError,
                                UploadRejected, now_local, parse_datetime, parse_day)

log = logging.getLogger(__name__)

SITE_DIR = storage.REPO_ROOT / "site"
TOKEN_HEADER = "x-tracker-token"
JSON_LIMIT = 8 * 1024 * 1024
MULTIPART_OVERHEAD = 1024 * 1024           # boundaries, headers, the small form fields
MAX_PARTS = 8
PREVIEW_CACHE_SIZE = 50
CV_TIMEOUT_S = 20.0
DOCX_MAX_UNZIPPED = 150 * 1024 * 1024
PREVIEW_MAX_CHARS = 500_000
PREVIEW_MAX_BLOCKS = 5000
BACKUPS_KEPT = 10
BACKUP_SUFFIX = ".tracker-backup.zip"
ICS_FILE = "calendar.ics"
FIELD_KEYS = ("contact", "notes", "follow_up", "date_applied")
SETTINGS_KEYS = ("data_folder", "pages_url", "statuses", "stale_days", "jobs_data_dir")
DATA_FILES = {"jobs.json": "application/json", "closed.json": "application/json",
              "status.json": "application/json", "feed.xml": "application/rss+xml; charset=utf-8"}
STATIC_TYPES = {".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon",
                ".webmanifest": "application/manifest+json"}
_STATIC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_APP_SCRIPT_RE = re.compile(r"<script\b[^>]*\bsrc=[\"']?(?:\./)?app\.js\b", re.I)

BASE_HEADERS = [(b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"),
                (b"referrer-policy", b"no-referrer"),
                (b"cross-origin-resource-policy", b"same-origin"),
                (b"cross-origin-opener-policy", b"same-origin")]
API_HEADERS = [(b"cache-control", b"no-store"),
               (b"content-security-policy", b"default-src 'none'; frame-ancestors 'none'; sandbox")]


class ApiError(Exception):
    def __init__(self, status: int, message: str, **extra: Any):
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra


# ---------------------------------------------------------------- small helpers

def safe_url(url: Any) -> str | None:
    return report.safe_url(url)


def _only(data: dict, allowed: tuple[str, ...] | set[str]) -> None:
    bad = sorted(set(data) - set(allowed))
    if bad:
        raise ApiError(400, f"unknown field(s): {', '.join(bad)}")


def _text(value: Any, name: str, *, max_len: int = 100_000, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ApiError(400, f"{name} must be text")
    value = value.encode("utf-8", "replace").decode("utf-8", "replace")
    value = _CTRL_RE.sub("", value.replace("\r\n", "\n").replace("\r", "\n"))
    if len(value) > max_len:
        raise ApiError(400, f"{name} is too long")
    if required and not value.strip():
        raise ApiError(400, f"{name} is required")
    return value


def _day(value: Any, name: str) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not _DATE_RE.match(value) or parse_day(value) is None:
        raise ApiError(400, f"{name} must be YYYY-MM-DD")
    return value


def _fields(value: Any) -> dict:
    """Validated {contact, notes, follow_up, date_applied} from a request."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ApiError(400, "fields must be an object")
    _only(value, FIELD_KEYS)
    out: dict[str, Any] = {}
    for k, v in value.items():
        if k in ("contact", "notes"):
            out[k] = _text(v, k)
        else:
            out[k] = _day(v, k)
    return out


def _same_text(a: str | None, b: str | None) -> bool:
    def norm(s: str | None) -> str:
        return (s or "").replace("\r\n", "\n").strip()
    return a is not None and b is not None and norm(a) == norm(b)


def _public_jd(res: dict) -> dict:
    """A JD fetch result for the page: without the untrusted HTML, plus plain text."""
    out = {k: v for k, v in res.items() if k != "html"}
    if res.get("ok") and isinstance(res.get("markdown"), str):
        out["text"] = jd_plain(res["markdown"])
    return out


def inject_config(page: str, token: str, nonce: str) -> str:
    """index.html with window.TRACKER set by an inline script placed before app.js."""
    cfg = json.dumps({"token": token, "apiBase": "/api"}, ensure_ascii=True)
    cfg = (cfg.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026"))
    tag = f'<script nonce="{nonce}">window.TRACKER = {cfg};</script>\n'
    m = _APP_SCRIPT_RE.search(page)
    if m:
        return page[:m.start()] + tag + page[m.start():]
    i = page.lower().find("</head>")
    if i >= 0:
        return page[:i] + tag + page[i:]
    return tag + page


def open_in_default_app(path: Path) -> None:
    """Explorer/Finder for folders, the default app for files. Never a shell."""
    if sys.platform == "win32":
        os.startfile(str(path))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(["xdg-open", str(path)], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


# ---------------------------------------------------------------- JD text and CV text

def jd_input(value: Any) -> str:
    """Safe Markdown for job_description.md from JD text the page sent.

    {"markdown": md} (or a bare string) is Markdown, e.g. the fetched JD after
    editing; {"text": plain} is pasted plain text and is escaped with
    jd.plain_markdown. Markdown that could carry HTML, an image or an unsafe
    link (jd.unsafe_markdown) is stored as escaped plain text instead, so every
    saved JD keeps scraper/jd.py's guarantee.
    """
    from scraper import jd
    if isinstance(value, dict):
        _only(value, ("markdown", "text", "edited"))
        if ("markdown" in value) == ("text" in value):
            raise ApiError(400, "send the job description as jd.markdown or jd.text")
        if "text" in value:
            text = _text(value["text"], "job description", max_len=2_000_000, required=True)
            return jd.plain_markdown(text)
        value = value["markdown"]
    md = _text(value, "job description", max_len=2_000_000, required=True)
    if jd.unsafe_markdown(md):
        return jd.plain_markdown(jd.unescape_markdown(md))
    return md


def jd_plain(md: str | None) -> str | None:
    """Saved JD Markdown as plain text (Copy, CSV, report.html)."""
    if md is None:
        return None
    from scraper import jd
    return jd.unescape_markdown(md)


NOT_SEARCHABLE = "its text is not searchable"


_OLD_TAIL = "keyword match skipped"          # older cvtext notes ended with this


def cv_note(note: str) -> str:
    """cvtext's note (why the CV could not be read) plus what that means here:
    the text is only used for search."""
    note = (note or "").strip()
    if note.endswith(NOT_SEARCHABLE):
        return note
    if note.endswith(_OLD_TAIL):
        note = note[: -len(_OLD_TAIL)].rstrip(" -\u2013")
    return f"{note or 'could not read the CV'} - {NOT_SEARCHABLE}"


def extract_cv_text(path: str | Path) -> tuple[str | None, str]:
    """CV text for the search index, off the request thread:
    cvtext.extract_text_with_timeout runs the extraction in a separate process
    killed after CV_TIMEOUT_S (hostile PDFs can make pypdf spin). Returns
    (text, "") or (None, note). Never raises: a failed read never fails a save."""
    try:
        text, note = cvtext.extract_text_with_timeout(path, seconds=CV_TIMEOUT_S)
    except Exception as e:                          # its contract is "never raises"
        log.info("CV text extraction failed: %s", e)
        return None, cv_note(f"couldn't read the CV ({type(e).__name__})")
    if text is None:
        return None, cv_note(note)
    return text, ""


# ---------------------------------------------------------------- multipart

class Part:
    def __init__(self) -> None:
        self.headers: dict[bytes, bytes] = {}
        self.name = ""
        self.filename: str | None = None
        self.data = bytearray()


def parse_multipart(body: bytes, content_type: str) -> tuple[dict[str, str], list[Part]]:
    """Parse a multipart/form-data body that is already in memory."""
    from python_multipart.multipart import MultipartParser, parse_options_header

    ctype, params = parse_options_header(content_type or "")
    if ctype.lower() != b"multipart/form-data":
        raise ApiError(415, "expected multipart/form-data")
    boundary = params.get(b"boundary")
    if not boundary:
        raise ApiError(400, "multipart boundary missing")
    parts: list[Part] = []
    cur: dict[str, Any] = {"part": None, "field": bytearray(), "value": bytearray()}

    def on_part_begin() -> None:
        cur["part"] = Part()

    def on_header_field(data: bytes, start: int, end: int) -> None:
        cur["field"] += data[start:end]

    def on_header_value(data: bytes, start: int, end: int) -> None:
        cur["value"] += data[start:end]

    def on_header_end() -> None:
        cur["part"].headers[bytes(cur["field"]).lower()] = bytes(cur["value"])
        cur["field"], cur["value"] = bytearray(), bytearray()

    def on_headers_finished() -> None:
        part: Part = cur["part"]
        raw = part.headers.get(b"content-disposition", b"")
        _disp, opts = parse_options_header(raw)
        part.name = opts.get(b"name", b"").decode("utf-8", "replace")
        if b"filename" in opts:
            part.filename = opts[b"filename"].decode("utf-8", "replace")
        else:
            m = re.search(rb"filename\*\s*=\s*(?:UTF-8|utf-8)''([^;\s]+)", raw)
            if m:
                from urllib.parse import unquote_to_bytes
                part.filename = unquote_to_bytes(m.group(1)).decode("utf-8", "replace")

    def on_part_data(data: bytes, start: int, end: int) -> None:
        cur["part"].data += data[start:end]

    def on_part_end() -> None:
        parts.append(cur["part"])
        if len(parts) > MAX_PARTS:
            raise ApiError(400, "too many form fields")

    parser = MultipartParser(boundary, {
        "on_part_begin": on_part_begin, "on_header_field": on_header_field,
        "on_header_value": on_header_value, "on_header_end": on_header_end,
        "on_headers_finished": on_headers_finished, "on_part_data": on_part_data,
        "on_part_end": on_part_end})
    try:
        parser.write(body)
        parser.finalize()
    except ApiError:
        raise
    except Exception as e:
        raise ApiError(400, f"bad multipart body ({type(e).__name__})") from None
    fields = {p.name: bytes(p.data).decode("utf-8", "replace") for p in parts
              if p.filename is None}
    files = [p for p in parts if p.filename is not None and p.filename != ""]
    return fields, files


async def read_body(request: Request, limit: int) -> bytes:
    """The request body, refusing (413) as soon as it exceeds `limit` bytes.

    A Content-Length above the limit is refused before reading anything; a
    body without one is counted while it streams in. Nothing touches disk.
    """
    cl = request.headers.get("content-length")
    if cl is not None:
        if not cl.strip().isdigit():
            raise ApiError(400, "bad Content-Length")
        if int(cl) > limit:
            raise ApiError(413, "request is too large (files may be at most 20 MB)")
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > limit:
            raise ApiError(413, "request is too large (files may be at most 20 MB)")
    return bytes(buf)


async def read_json(request: Request, limit: int = JSON_LIMIT, *, required: bool = True) -> dict:
    raw = await read_body(request, limit)
    if not raw.strip():
        if required:
            raise ApiError(400, "a JSON body is required")
        return {}
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        raise ApiError(400, "the body is not valid JSON") from None
    if not isinstance(data, dict):
        raise ApiError(400, "the JSON body must be an object")
    return data


async def read_upload(request: Request, extra: int = MULTIPART_OVERHEAD) -> tuple[dict, Part]:
    """(form fields, the one file in field 'file'); size/type/magic checked."""
    body = await read_body(request, MAX_UPLOAD_BYTES + extra)
    fields, files = parse_multipart(body, request.headers.get("content-type", ""))
    files = [p for p in files if p.name == "file"]
    if len(files) != 1:
        raise ApiError(400, "send exactly one file in the form field 'file'")
    part = files[0]
    if len(part.data) > MAX_UPLOAD_BYTES:
        raise ApiError(413, "file is larger than 20 MB")
    storage.validate_upload(part.filename or "", bytes(part.data[:SNIFF_BYTES]), len(part.data))
    return fields, part


# ---------------------------------------------------------------- docx preview

class _Blocks(HTMLParser):
    """mammoth's HTML -> plain-text blocks. No HTML survives: only text."""
    KINDS = {"p": "paragraph", "li": "list_item", "td": "cell", "th": "cell",
             "caption": "paragraph", "blockquote": "paragraph",
             **{f"h{i}": "heading" for i in range(1, 7)}}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[dict] = []
        self.stack: list[str] = []
        self.buf: list[str] = []
        self.skip = 0
        self.size = 0
        self.truncated = False

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in ("script", "style", "template"):
            self.skip += 1
        elif tag == "br":
            self.buf.append("\n")
        elif tag in self.KINDS:
            self._flush()
            self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "template"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.KINDS:
            self._flush()
            if tag in self.stack:
                del self.stack[len(self.stack) - 1 - self.stack[::-1].index(tag)]

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.buf.append(data)

    def _flush(self) -> None:
        text = re.sub(r"[ \t\r\f\v]+", " ", "".join(self.buf)).strip()
        self.buf = []
        if not text or self.truncated:
            return
        if len(self.blocks) >= PREVIEW_MAX_BLOCKS or self.size + len(text) > PREVIEW_MAX_CHARS:
            self.truncated = True
            return
        tag = self.stack[-1] if self.stack else "p"
        block = {"type": self.KINDS.get(tag, "paragraph"), "text": text}
        if block["type"] == "heading":
            block["level"] = int(tag[1])
        self.blocks.append(block)
        self.size += len(text)

    def close(self) -> None:
        super().close()
        self._flush()


def html_blocks(markup: str) -> tuple[list[dict], bool]:
    p = _Blocks()
    p.feed(markup)
    p.close()
    return p.blocks, p.truncated


def docx_preview(path: Path) -> dict:
    try:
        import mammoth
    except ImportError:
        return {"available": False, "kind": "docx",
                "reason": "mammoth is not installed; use Open to see the file"}
    try:
        with zipfile.ZipFile(path) as z:
            if sum(i.file_size for i in z.infolist()) > DOCX_MAX_UNZIPPED:
                return {"available": False, "kind": "docx",
                        "reason": "the .docx is too large to preview; use Open"}
        with open(path, "rb") as fh:
            result = mammoth.convert_to_html(
                fh, convert_image=mammoth.images.img_element(lambda image: {}))
        blocks, truncated = html_blocks(result.value)
        return {"available": True, "kind": "docx", "blocks": blocks, "truncated": truncated}
    except Exception as e:
        log.info("docx preview failed for %s: %s", path.name, e)
        return {"available": False, "kind": "docx",
                "reason": f"couldn't read the .docx ({type(e).__name__}); use Open"}


def text_preview(path: Path) -> dict:
    data = path.read_bytes()[:PREVIEW_MAX_CHARS * 2]
    utf16 = data[:2] in (b"\xff\xfe", b"\xfe\xff")
    text = None
    for enc in ("utf-16",) if utf16 else ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = data.decode("latin-1")
    text = _CTRL_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))[:PREVIEW_MAX_CHARS]
    blocks = [{"type": "paragraph", "text": p.strip("\n")}
              for p in re.split(r"\n\s*\n", text) if p.strip()][:PREVIEW_MAX_BLOCKS]
    return {"available": True, "kind": "text", "blocks": blocks, "truncated": False}


# ---------------------------------------------------------------- backups

def is_link(path: Path) -> bool:
    """A symlink or a Windows directory junction (is_symlink() is False for
    junctions). Other reparse points, e.g. OneDrive cloud-only placeholders,
    are ordinary files and folders here. Unreadable -> treated as a link."""
    try:
        if path.is_symlink():
            return True
        if hasattr(path, "is_junction"):                    # Python 3.12+
            return path.is_junction()
        tag = getattr(os.lstat(path), "st_reparse_tag", 0)  # Python 3.11 on Windows
        return bool(tag) and tag == getattr(stat_module, "IO_REPARSE_TAG_MOUNT_POINT", None)
    except OSError:
        return True


def make_backup(root: Path, now: datetime, keep: int = BACKUPS_KEPT) -> dict:
    """Zip the data folder (without backups/) into backups/; keep the newest `keep`."""
    backups = root / storage.BACKUPS
    backups.mkdir(parents=True, exist_ok=True)
    stem = now.strftime("%Y-%m-%d_%H%M%S")
    target = backups / f"{stem}{BACKUP_SUFFIX}"
    n = 2
    while target.exists():
        target = backups / f"{stem}-{n}{BACKUP_SUFFIX}"
        n += 1
    fd, tmp = tempfile.mkstemp(dir=backups, prefix=".tmp-", suffix=".part")
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
            for dirpath, dirnames, filenames in os.walk(root):
                here = Path(dirpath)
                rel = here.relative_to(root)
                dirnames[:] = sorted(d for d in dirnames
                                     if not is_link(here / d)
                                     and not (rel == Path(".") and d == storage.BACKUPS))
                for f in sorted(filenames):
                    p = here / f
                    if f.startswith(".tmp-") or is_link(p):
                        continue
                    z.write(p, arcname=(rel / f).as_posix())
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    all_backups = sorted(p for p in backups.iterdir()
                         if p.is_file() and p.name.endswith(BACKUP_SUFFIX))
    deleted = []
    for old in all_backups[:-keep] if keep > 0 else []:
        try:
            old.unlink()
            deleted.append(old.name)
        except OSError as e:
            log.warning("could not delete old backup %s: %s", old.name, e)
    kept = [p.name for p in all_backups if p.name not in deleted]
    return {"file": target.name, "path": str(target), "size": target.stat().st_size,
            "kept": kept, "deleted": deleted}


# ---------------------------------------------------------------- the tracker

class Tracker:
    """All server-side state and behaviour; the routes below are thin wrappers."""

    def __init__(self, *, port: int, token: str, data_folder: str | None = None,
                 home: str | Path | None = None, clock: Callable[[], datetime] = now_local,
                 jd_fetch: Callable[[dict], dict] | None = None,
                 cv_extract: Callable[[Path], tuple[str | None, str]] | None = None,
                 opener: Callable[[Path], None] | None = None, report_delay: float = 1.0,
                 on_quit: Callable[[], None] | None = None, site_dir: Path = SITE_DIR):
        self.port = int(port)
        self.token = token
        self.home = Path(home) if home else st.app_dir()
        self.settings_file = st.settings_path(self.home)
        self.override = str(data_folder) if data_folder else None
        self.clock = clock
        self._jd_fetch = jd_fetch
        self._http = None
        self.cv_extract = cv_extract or extract_cv_text
        self.opener = opener or open_in_default_app
        self.on_quit = on_quit
        self.site_dir = Path(site_dir)
        self.lock = threading.RLock()
        self._backup_lock = threading.Lock()
        self.store: Store | None = None
        self.index: Index | None = None
        self.setup_error: str | None = None
        self._folder_missing = False      # setup_error is "the data folder is missing"
        self.pages_url_error: str | None = None
        self._logged_pages_error: str | None = None
        self.has_file = st.exists(self.settings_file)
        self.file_settings = st.load(self.settings_file)
        self.settings = self.effective_settings()
        self._jobs_cache: dict[str, tuple[tuple, dict | None]] = {}
        self._previews: OrderedDict[str, dict] = OrderedDict()
        self.reporter = report.Debouncer(self.write_report, delay=report_delay)
        self.allowed_hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        self.allowed_origins = {f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}"}

    # ------------------------------------------------------------ lifecycle

    def _file_settings_copy(self) -> st.Settings:
        """The settings file's values; a stored Pages URL that the validator now
        refuses (an older file) becomes "" and is reported as pages_url_error,
        never fatal: the CSP then allows 'self' only and Load is off."""
        s = st.from_json(self.file_settings.to_json())
        try:
            s.pages_url = st.clean_pages_url(s.pages_url)
            self.pages_url_error = None
        except st.SettingsError as e:
            raw = s.pages_url if isinstance(s.pages_url, str) else repr(s.pages_url)
            self.pages_url_error = (f"The saved address of your published job site "
                                    f"({raw[:200]!r}) was not used: {e}")
            if self._logged_pages_error != self.pages_url_error:
                log.warning("%s", self.pages_url_error)
                self._logged_pages_error = self.pages_url_error
            s.pages_url = ""
        return s

    def effective_settings(self) -> st.Settings:
        s = self._file_settings_copy()
        if self.override:
            s.data_folder = self.override
        return s

    @property
    def has_settings(self) -> bool:
        return self.has_file or bool(self.override)

    def start(self) -> None:
        """Startup: open the data folder, sync the index, closed postings, report."""
        if self.has_settings:
            self.open_data()

    def stop(self) -> None:
        try:
            self.reporter.flush()
        finally:
            if self.index is not None:
                self.index.close()

    def open_data(self) -> None:
        """Open the configured data folder. It is created only for --data-folder
        (an explicit choice); a configured folder that is gone becomes
        setup_error (the page shows "Fix the data folder"), never a new empty one.
        First-run setup and Save folder create it in put_settings."""
        s = self.effective_settings()
        ready = False
        try:
            clean = st.validate(s)
            ready = self._is_ready(clean.data_folder)
            # Only a folder never set up before may be made here (a settings file
            # from an older version, or --data-folder); a set-up one that is gone
            # is reported.
            store = Store(clean.data_folder, clock=self.clock, statuses=clean.statuses,
                          create=bool(self.override) or not ready)
        except (TrackerError, OSError) as e:
            if str(e) != self.setup_error:
                log.warning("data folder not usable: %s", e)
            with self.lock:
                self.store, self.setup_error, self.settings = None, str(e), s
                self._folder_missing = isinstance(e, storage.DataFolderMissing)
            return
        with self.lock:
            if self.index is None:
                self.index = Index(st.index_path(self.home), cv_text_fn=self._cv_text_only)
            self.store, self.settings, self.setup_error = store, clean, None
            self._folder_missing = False
        if not ready and not self.override:
            self._mark_ready(store.root)
        try:
            counts = self.index.sync(store)
            log.info("index sync: %s", counts)
        except Exception:
            log.exception("index sync failed")
        self.update_closed()
        self.reporter.schedule()
        self.reporter.flush()

    def _cv_text_only(self, path: Path) -> str | None:
        return self.cv_extract(path)[0]

    def _is_ready(self, folder: str | Path) -> bool:
        ready = self.file_settings.data_folder_ready
        if not isinstance(ready, str) or not ready:
            return False
        try:
            return (os.path.normcase(str(Path(ready).resolve()))
                    == os.path.normcase(str(Path(folder).resolve())))
        except OSError:
            return False

    def _mark_ready(self, root: Path) -> None:
        """Record in the settings file that root is set up. The other values are
        written back exactly as read (a stale Pages URL stays for the user to see)."""
        if not self.has_file:
            return
        with self.lock:
            data = {**self.file_settings.to_json(), "data_folder_ready": str(root)}
            try:
                storage.atomic_write_json(self.settings_file, data)
                self.file_settings = st.from_json(data)
            except (OSError, TrackerError) as e:
                log.warning("could not record the data folder in the settings: %s", e)

    def _live_store(self) -> Store | None:
        """self.store if its folder is still there. A folder that vanished while
        running (renamed, moved, sync) turns into setup_error, so nothing writes
        into, or quietly recreates, a missing folder. When the last error was a
        missing folder, it is tried again (e.g. OneDrive finished syncing)."""
        store = self.store
        if store is not None:
            try:
                storage.check_layout(store.root)
                return store
            except storage.DataFolderError as e:
                log.warning("data folder not usable: %s", e)
                with self.lock:
                    if self.store is store:
                        self.store, self.setup_error = None, str(e)
                        self._folder_missing = isinstance(e, storage.DataFolderMissing)
                return None
        if self._folder_missing and self.has_settings:
            self.open_data()
            return self.store
        return None

    def need_store(self) -> Store:
        store = self._live_store()
        if store is None:
            raise ApiError(409, "setup required: choose a data folder in Settings",
                           code="setup_required", setup_error=self.setup_error)
        return store

    def today(self) -> date:
        return self.clock().date()

    def http(self):
        if self._http is None:
            from scraper.http import HttpClient
            self._http = HttpClient()
        return self._http

    # ------------------------------------------------------------ jobs data (read-only)

    def jobs_dir(self) -> Path:
        return self.settings.jobs_dir()

    def _load_jobs_file(self, path: Path) -> dict | None:
        try:
            stat = path.stat()
        except OSError:
            return None
        key = (stat.st_mtime_ns, stat.st_size)
        cached = self._jobs_cache.get(str(path))
        if cached and cached[0] == key:
            return cached[1]
        try:
            idx: dict | None = attention.read_jobs_file(path)
        except (OSError, ValueError) as e:
            log.warning("cannot read %s: %s", path.name, e)
            idx = None
        self._jobs_cache[str(path)] = (key, idx)
        return idx

    def jobs(self) -> tuple[dict | None, dict | None]:
        d = self.jobs_dir()
        return self._load_jobs_file(d / "jobs.json"), self._load_jobs_file(d / "closed.json")

    def find_job(self, job_id: str, client_job: Any = None) -> dict:
        jobs, closed = self.jobs()
        job = (jobs or {}).get(job_id) or (closed or {}).get(job_id)
        if job:
            return job
        if isinstance(client_job, dict) and client_job.get("id") == job_id:
            # Jobs loaded from the published site on a computer without the scrape.
            clean: dict[str, Any] = {"id": job_id}
            for k in storage.SNAPSHOT_FIELDS:
                if k in client_job:
                    clean[k] = client_job[k]
            for k in ("company", "title"):
                if not isinstance(clean.get(k), str) or not clean[k].strip():
                    raise ApiError(400, f"job.{k} is required")
            if clean.get("url") not in (None, "") and safe_url(clean.get("url")) is None:
                raise ApiError(400, "job.url must be an http(s) link")
            return clean
        raise ApiError(404, f"job {job_id!r} is not in jobs.json or closed.json",
                       code="job_not_found")

    def job_for_record(self, rec: dict) -> dict:
        from scraper import jd
        job_id = rec.get("job_id")
        if not job_id:
            raise jd.JDUnavailable("added manually: paste the description", "manual")
        jobs, closed = self.jobs()
        job = (jobs or {}).get(job_id) or (closed or {}).get(job_id)
        return job or {**(rec.get("job_snapshot") or {}), "id": job_id}

    def update_closed(self) -> int:
        """Persist "Posting closed" (attention.posting_closed_updates). Returns changes."""
        store = self.store
        if store is None:
            return 0
        jobs, closed = self.jobs()
        changes = attention.posting_closed_updates(store.list_all(), jobs, closed, self.today())
        for app_id, value in changes:
            try:
                store.update(app_id, posting_closed_on=value)
                self.reindex(app_id)
            except (NotFound, ValueError) as e:
                log.info("posting closed update skipped for %s: %s", app_id, e)
        if changes:
            self.reporter.schedule()
        return len(changes)

    # ------------------------------------------------------------ index + report

    def reindex(self, app_id: str) -> None:
        if self.index is None or self.store is None:
            return
        try:
            self.index.index_one(self.store, app_id)
        except NotFound:
            self.index.remove(app_id)
        except Exception:
            log.exception("index update failed for %s", app_id)

    def changed(self, app_id: str | None = None, *, removed: bool = False) -> None:
        if app_id and self.index is not None:
            if removed:
                try:
                    self.index.remove(app_id)
                except Exception:
                    log.exception("index remove failed")
            else:
                self.reindex(app_id)
        self.reporter.schedule()

    def write_report(self) -> None:
        store = self._live_store()
        if store is None:
            return
        jobs, closed = self.jobs()
        s = self.settings
        report.generate(store, statuses=s.statuses, cv_names=s.cv_names, stale_days=s.stale_days,
                        jobs_index=jobs, closed_index=closed, now=self.clock())

    # ------------------------------------------------------------ views

    def _ctx(self) -> dict:
        jobs, closed = self.jobs()
        return {"jobs": jobs, "closed": closed, "names": self.settings.cv_names, "tracked": None}

    def _tracked(self, ctx: dict) -> set:
        if ctx["tracked"] is None:
            ctx["tracked"] = {r.get("job_id") for r in self.need_store().list_all()
                              if r.get("job_id")}
        return ctx["tracked"]

    @staticmethod
    def _safe_snapshot(snap: Any) -> dict:
        snap = dict(snap) if isinstance(snap, dict) else {}
        if "url" in snap:
            snap["url"] = safe_url(snap.get("url"))
        return snap

    def view(self, folder: Path, rec: dict, ctx: dict) -> dict:
        out = dict(rec)
        out["job_snapshot"] = self._safe_snapshot(rec.get("job_snapshot"))
        out["job_links"] = [{**link, "previous_snapshot": self._safe_snapshot(
            link.get("previous_snapshot"))} for link in rec.get("job_links") or []
            if isinstance(link, dict)]
        out["folder"] = folder.name
        state = attention.posting_closed(rec, ctx["jobs"], ctx["closed"])
        out["posting_closed"] = state is not None
        if state and not out.get("posting_closed_on"):
            out["posting_closed_on"] = state.get("closed_on")
        out["repost"] = []
        if state is not None and ctx["jobs"]:
            for c in attention.repost_candidates(rec, ctx["jobs"], closed_index=ctx["closed"],
                                                 tracked_ids=self._tracked(ctx)):
                job = c["job"]
                out["repost"].append({"job_id": job.get("id"), "company": job.get("company"),
                                      "title": job.get("title"), "location": job.get("location"),
                                      "url": safe_url(job.get("url")), "posted": job.get("posted"),
                                      "score": c["score"]})
        cvs = [f for f in rec.get("files") or [] if f.get("kind") == "cv"]
        if cvs:
            cv = cvs[-1]
            sha = str(cv.get("sha256") or "").lower()
            out["cv"] = {"file": cv.get("file"), "original_name": cv.get("original_name"),
                         "sha256": sha, "name": ctx["names"].get(sha) or cv.get("original_name")}
        else:
            out["cv"] = None
        hist = rec.get("status_history") or []
        out["last_change"] = hist[-1].get("at") if hist else None
        return out

    def get_view(self, app_id: str, *, with_jd: bool = True) -> dict:
        store = self.need_store()
        folder = store.folder_of(app_id)
        rec = store.load(app_id)
        out = self.view(folder, rec, self._ctx())
        if with_jd:
            out["jd_markdown"] = store.read_jd(app_id)
            out["jd_text"] = jd_plain(out["jd_markdown"])
            out["jd_html_saved"] = (folder / storage.JD_HTML).is_file()
        return out

    def list_view(self) -> dict:
        store = self.need_store()
        self.update_closed()
        good, _bad = store.scan()
        ctx = self._ctx()
        ctx["tracked"] = {r.get("job_id") for _f, r in good if r.get("job_id")}
        apps = [self.view(f, r, ctx) for f, r in good]
        apps.sort(key=lambda a: (a.get("date_applied") or "", a.get("created_at") or ""),
                  reverse=True)
        counts: dict[str, int] = {}
        for a in apps:
            counts[a["status"]] = counts.get(a["status"], 0) + 1
        return {"applications": apps, "counts": counts, "statuses": list(self.settings.statuses),
                "jobs_loaded": ctx["jobs"] is not None}

    # ------------------------------------------------------------ JD

    def fetch_jd(self, job: dict) -> dict:
        """One JD fetch; any failure becomes the paste result, never an error."""
        from scraper import jd
        try:
            if self._jd_fetch is not None:
                res = self._jd_fetch(job)
            else:
                res = jd.fetch_description(job, http=self.http())
        except jd.JDUnavailable as e:
            return {"ok": False, "paste": True, "reason": e.reason, "platform": e.platform}
        except Exception as e:                     # defence in depth: Saved never fails
            log.warning("JD fetch failed for %s: %r", job.get("id"), e)
            return {"ok": False, "paste": True, "platform": None,
                    "reason": f"fetch failed ({type(e).__name__}); paste the description"}
        md = res.get("markdown") if isinstance(res, dict) else None
        if not isinstance(md, str) or not md.strip():
            return {"ok": False, "paste": True, "platform": None,
                    "reason": "no description came back; paste it"}
        html_raw = res.get("html")
        return {"ok": True, "markdown": md, "html": html_raw if isinstance(html_raw, str) else None,
                "source": str(res.get("source") or "") or None,
                "fetched_at": storage.iso(self.clock())}

    def _remember_preview(self, job_id: str, res: dict) -> None:
        with self.lock:
            self._previews[job_id] = res
            self._previews.move_to_end(job_id)
            while len(self._previews) > PREVIEW_CACHE_SIZE:
                self._previews.popitem(last=False)

    def apply_jd(self, app_id: str, markdown: str, job_id: str | None) -> dict:
        """Save JD text sent by the page.

        Unchanged text is a no-op. Text equal to the last preview fetch of this
        job keeps that fetch's source and original HTML; other text over an
        existing JD is an edit; text with no JD before is a paste.
        """
        store = self.need_store()
        rec = store.load(app_id)
        current = store.read_jd(app_id)
        if _same_text(current, markdown):
            return rec
        preview = self._previews.get(job_id) if job_id else None
        if preview and current is None:
            return store.save_jd(app_id, markdown, html=preview.get("html"),
                                 fetched_from=preview.get("source"),
                                 fetched_at=preview.get("fetched_at"),
                                 edited=not _same_text(preview.get("markdown"), markdown))
        if current is not None:
            return store.save_jd(app_id, markdown, fetched_from=rec["jd"].get("fetched_from"),
                                 fetched_at=rec["jd"].get("fetched_at"), edited=True)
        return store.save_jd(app_id, markdown, fetched_from="pasted")

    def _jd_after_create(self, app_id: str, job: dict, md: str | None, fetch: bool) -> dict | None:
        store = self.need_store()
        if md is not None:
            self.apply_jd(app_id, md, job.get("id"))
            rec = store.load(app_id)
            return {"ok": True, "source": rec["jd"].get("fetched_from")}
        if not fetch:
            return None
        res = self.fetch_jd(job)
        if res["ok"]:
            store.save_jd(app_id, res["markdown"], html=res["html"], fetched_from=res["source"],
                          fetched_at=res["fetched_at"])
        return _public_jd(res)

    def preview_jd(self, data: dict) -> dict:
        _only(data, ("job_id", "job"))
        job_id = _text(data.get("job_id"), "job_id", max_len=300, required=True)
        job = self.find_job(job_id, data.get("job"))
        res = self.fetch_jd(job)
        if res["ok"]:
            self._remember_preview(job_id, res)
        return _public_jd(res)

    def put_jd(self, app_id: str, data: dict) -> dict:
        _only(data, ("markdown", "text", "edited"))
        md = jd_input(data)
        rec = self.need_store().load(app_id)
        self.apply_jd(app_id, md, rec.get("job_id"))
        self.changed(app_id)
        return {"application": self.get_view(app_id)}

    def fetch_jd_for(self, app_id: str, data: dict) -> dict:
        from scraper import jd
        _only(data, ("save",))
        store = self.need_store()
        rec = store.load(app_id)
        try:
            job = self.job_for_record(rec)
        except jd.JDUnavailable as e:
            res = {"ok": False, "paste": True, "reason": e.reason, "platform": e.platform}
        else:
            res = self.fetch_jd(job)
        if res["ok"] and data.get("save", True) is not False:
            store.save_jd(app_id, res["markdown"], html=res["html"], fetched_from=res["source"],
                          fetched_at=res["fetched_at"])
            self.changed(app_id)
        return {"jd": _public_jd(res), "application": self.get_view(app_id)}

    # ------------------------------------------------------------ create / update

    def _check_status(self, status: Any) -> str:
        if not isinstance(status, str) or status not in self.need_store().statuses:
            raise ApiError(400, f"unknown status {status!r}")
        return status

    @staticmethod
    def _interview_at_for_create(status: str, value: Any) -> str | None:
        """interview_at on POST /api/applications: same rules as the status route."""
        if value in (None, ""):
            return None
        if status != "Interview":
            raise ApiError(400, "interview_at is only allowed with status Interview")
        if not isinstance(value, str) or len(value) < 16 or parse_datetime(value) is None:
            raise ApiError(400, "interview_at must be a date-time (YYYY-MM-DDTHH:MM)")
        return value

    def create(self, data: dict) -> dict:
        _only(data, ("job_id", "job", "status", "fetch_jd", "jd", "fields", "note",
                     "interview_at"))
        store = self.need_store()
        job_id = _text(data.get("job_id"), "job_id", max_len=300, required=True)
        status = self._check_status(data.get("status") or "Saved")
        iv = self._interview_at_for_create(status, data.get("interview_at"))
        fields = _fields(data.get("fields"))
        note = _text(data.get("note"), "note", max_len=2000)
        md = jd_input(data["jd"]) if data.get("jd") is not None else None
        job = self.find_job(job_id, data.get("job"))
        on = parse_day(fields.get("date_applied")) if status not in ("Saved", "Withdrawn") else None
        # Untracked -> Interview in one step: the creating entry carries the time
        # (one history entry, one write).
        rec = store.create_from_job(job, status=status, on=on, note=note, interview_at=iv)
        try:
            jd_info = self._jd_after_create(rec["id"], job, md, data.get("fetch_jd", True) is not False)
            if fields:
                store.update(rec["id"], **fields)
        finally:
            self.changed(rec["id"])
        return {"application": self.get_view(rec["id"]), "jd": jd_info}

    def create_manual(self, data: dict) -> dict:
        _only(data, ("company", "title", "url", "location", "status", "jd", "fields", "note"))
        store = self.need_store()
        company = _text(data.get("company"), "company", max_len=200, required=True).strip()
        title = _text(data.get("title"), "title", max_len=300, required=True).strip()
        url = _text(data.get("url"), "url", max_len=2000).strip()
        if url and safe_url(url) is None:
            raise ApiError(400, "link must be an http:// or https:// address")
        location = _text(data.get("location"), "location", max_len=300).strip()
        status = self._check_status(data.get("status") or "Applied")
        fields = _fields(data.get("fields"))
        note = _text(data.get("note"), "note", max_len=2000)
        md = jd_input(data["jd"]) if data.get("jd") is not None else None
        on = parse_day(fields.get("date_applied")) if status not in ("Saved", "Withdrawn") else None
        rec = store.create_manual(company=company, title=title, url=url, location=location,
                                  status=status, on=on, note=note)
        try:
            if md is not None:
                store.save_jd(rec["id"], md, fetched_from="pasted")
            if fields:
                store.update(rec["id"], **fields)
        finally:
            self.changed(rec["id"])
        return {"application": self.get_view(rec["id"]),
                "jd": {"ok": True, "source": "pasted"} if md is not None else None}

    def set_status(self, app_id: str, data: dict) -> dict:
        _only(data, ("status", "note", "interview_at", "jd", "fields"))
        store = self.need_store()
        status = self._check_status(data.get("status"))
        note = _text(data.get("note"), "note", max_len=2000)
        fields = _fields(data.get("fields"))
        iv = data.get("interview_at")
        if iv not in (None, ""):
            if status != "Interview":
                raise ApiError(400, "interview_at is only allowed with status Interview")
            if not isinstance(iv, str) or len(iv) < 16 or parse_datetime(iv) is None:
                raise ApiError(400, "interview_at must be a date-time (YYYY-MM-DDTHH:MM)")
        else:
            iv = None
        md = jd_input(data["jd"]) if data.get("jd") is not None else None
        rec = store.load(app_id)
        try:
            if md is not None:
                self.apply_jd(app_id, md, rec.get("job_id"))
            store.set_status(app_id, status, note=note, interview_at=iv)
            if fields:
                store.update(app_id, **fields)
        finally:
            self.changed(app_id)
        return {"application": self.get_view(app_id)}

    def patch(self, app_id: str, data: dict) -> dict:
        _only(data, FIELD_KEYS + ("job_snapshot",))
        store = self.need_store()
        clean = _fields({k: v for k, v in data.items() if k in FIELD_KEYS})
        if "job_snapshot" in data:
            snap = data["job_snapshot"]
            if not isinstance(snap, dict):
                raise ApiError(400, "job_snapshot must be an object")
            _only(snap, storage.SNAPSHOT_FIELDS)
            snap = dict(snap)
            for k, v in snap.items():
                if k == "tags":
                    if not isinstance(v, list) or not all(isinstance(t, str) for t in v):
                        raise ApiError(400, "job_snapshot.tags must be a list of text")
                elif v is not None:
                    snap[k] = _text(v, f"job_snapshot.{k}", max_len=2000).strip()
            for k in ("company", "title"):
                if k in snap and not snap[k]:
                    raise ApiError(400, f"job_snapshot.{k} may not be empty")
            if snap.get("url") and safe_url(snap["url"]) is None:
                raise ApiError(400, "job_snapshot.url must be an http(s) link")
            clean["job_snapshot"] = snap
        store.load(app_id)
        try:
            store.update(app_id, **clean)
        finally:
            self.changed(app_id)
        return {"application": self.get_view(app_id)}

    def snooze(self, app_id: str, data: dict) -> dict:
        _only(data, ("days",))
        days = data.get("days", 7)
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 365:
            raise ApiError(400, "days must be a whole number from 1 to 365")
        self.need_store().snooze(app_id, days, today=self.today())
        self.changed(app_id)
        return {"application": self.get_view(app_id)}

    def link_job(self, app_id: str, data: dict) -> dict:
        _only(data, ("job_id",))
        store = self.need_store()
        job_id = _text(data.get("job_id"), "job_id", max_len=300, required=True)
        jobs, _closed = self.jobs()
        job = (jobs or {}).get(job_id)
        if job is None:
            raise ApiError(404, f"job {job_id!r} is not an open posting in jobs.json",
                           code="job_not_found")
        store.link_job(app_id, job)
        self.changed(app_id)
        return {"application": self.get_view(app_id)}

    def delete(self, app_id: str) -> dict:
        dest = self.need_store().delete(app_id)
        self.changed(app_id, removed=True)
        return {"ok": True, "trashed_to": dest.name}

    # ------------------------------------------------------------ files

    def duplicate_info(self, sha: str, exclude_app: str | None) -> dict | None:
        uses = self.need_store().find_by_sha256(sha, exclude_app=exclude_app)
        apps: dict[str, dict] = {}
        for u in uses:
            apps.setdefault(u["app_id"], u)
        if not apps:
            return None
        n = len(apps)
        first = next(iter(apps.values()))
        name = self.settings.cv_names.get(sha) or first.get("original_name") or first.get("file")
        return {"count": n, "name": name,
                "message": f"Same CV as used for {n} other application{'s' if n != 1 else ''}"
                           f" ({name})",
                "uses": [{"app_id": u["app_id"], "company": u.get("company"),
                          "title": u.get("title"), "date_applied": u.get("date_applied"),
                          "original_name": u.get("original_name")} for u in apps.values()]}

    def after_upload(self, app_id: str, entry: dict) -> dict:
        """CV text into the search index (never fails the save), then reindex."""
        store = self.need_store()
        sha = entry["sha256"]
        cv_text = None
        if entry["kind"] == "cv":
            try:
                path = store.resolve_file(app_id, entry["file"])
                text, note = self.cv_extract(path)
            except Exception as e:                  # a custom extractor misbehaving
                log.info("CV text extraction failed: %s", e)
                text, note = None, cv_note(f"couldn't read the CV ({type(e).__name__})")
            if not isinstance(text, str):
                text, note = None, cv_note(note if isinstance(note, str) else "")
            indexed = False
            if self.index is not None:
                try:
                    self.index.set_cv_text(sha, text or "")
                    indexed = text is not None
                except Exception:
                    log.exception("could not cache CV text")
            cv_text = {"indexed": indexed,
                       "note": note if text is None else ("" if indexed else
                                                          f"index unavailable - {NOT_SEARCHABLE}")}
        self.changed(app_id)
        return {"file": entry, "sha256": sha, "duplicate": self.duplicate_info(sha, app_id),
                "cv_text": cv_text, "application": self.get_view(app_id)}

    def add_file(self, app_id: str, fields: dict, part: Part) -> dict:
        kind = (fields.get("kind") or "cv").strip()
        if kind not in FILE_KINDS:
            raise ApiError(400, f"kind must be one of {', '.join(FILE_KINDS)}")
        entry = self.need_store().add_file(app_id, bytes(part.data), part.filename, kind=kind)
        return self.after_upload(app_id, entry)

    def check_cv(self, fields: dict, part: Part) -> dict:
        """Same-CV check for a dropped file before Save. Nothing is written."""
        store = self.need_store()
        _only(fields, ("app_id", "kind"))
        app_id = fields.get("app_id") or None
        if app_id:
            store.load(app_id)                      # NotFound -> 404
        data = bytes(part.data)
        sha = hashlib.sha256(data).hexdigest()
        return {"sha256": sha, "size": len(data), "duplicate": self.duplicate_info(sha, app_id)}

    def file_for(self, app_id: str, name: str) -> tuple[Path, dict]:
        """A file listed in the record, inside its folder; anything else is NotFound."""
        store = self.need_store()
        path = store.resolve_file(app_id, name)
        rec = store.load(app_id)
        entry = next((f for f in rec.get("files") or [] if f.get("file") == path.name), None)
        if entry is None or not _within(path, store.root):
            raise NotFound(f"no file {name!r}")
        return path, entry

    def remove_file(self, app_id: str, name: str) -> dict:
        path, _entry = self.file_for(app_id, name)
        self.need_store().remove_file(app_id, path.name)
        self.changed(app_id)
        return {"application": self.get_view(app_id)}

    def preview_file(self, app_id: str, name: str) -> dict:
        path, _entry = self.file_for(app_id, name)
        ext = path.suffix.lower()
        if ext == ".docx":
            return docx_preview(path)
        if ext in (".txt", ".md"):
            return text_preview(path)
        if ext == ".pdf":
            return {"available": False, "kind": "pdf",
                    "reason": "PDFs are shown with the browser's own viewer"}
        return {"available": False, "kind": ext.lstrip(".") or "file",
                "reason": "no preview for this file type; use Open"}

    def _open(self, path: Path) -> dict:
        store = self.need_store()
        if not _within(path, store.root):
            raise NotFound("not inside the data folder")
        try:
            self.opener(path.resolve())
        except OSError as e:
            raise ApiError(500, f"could not open it: {e}") from None
        return {"ok": True}

    def open_file(self, app_id: str, name: str) -> dict:
        path, _entry = self.file_for(app_id, name)
        if path.suffix.lower() not in ALLOWED_EXTENSIONS:
            raise ApiError(400, "this file type is not opened")
        return self._open(path)

    def open_folder(self, app_id: str) -> dict:
        return self._open(self.need_store().folder_of(app_id))

    def open_data_folder(self) -> dict:
        return self._open(self.need_store().root)

    # ------------------------------------------------------------ search, attention, CVs

    def search(self, q: str, limit: int) -> dict:
        """Application fields and the JD only; CV text is never searched here."""
        store = self.need_store()
        q = (q or "")[:500]
        if self.index is None:
            return {"query": q, "mode": None, "results": []}
        hits = self.index.search(q, limit=max(1, min(limit, 500)), include_cv=False)
        recs = {r["id"]: r for r in store.list_all()}
        out = []
        for h in hits:
            r = recs.get(h["id"])
            if r is None:
                continue
            snap = r.get("job_snapshot") or {}
            out.append({**h, "company": snap.get("company"), "title": snap.get("title"),
                        "status": r.get("status"), "date_applied": r.get("date_applied"),
                        "job_id": r.get("job_id")})
        return {"query": q, "mode": "fts5" if self.index.fts else "like", "results": out}

    def attention_view(self) -> dict:
        store = self.need_store()
        self.update_closed()
        jobs, closed = self.jobs()
        items = attention.needs_attention(store.list_all(), self.today(), jobs, closed,
                                          self.settings.stale_days)
        return {"items": items}

    def cvs_view(self) -> dict:
        store = self.need_store()
        names = self.settings.cv_names
        rows = []
        for sha, uses in storage.files_by_hash(store.list_all()).items():
            cv_uses = [u for u in uses if u.get("kind") == "cv"]
            if not cv_uses:
                continue
            days = sorted(d for d in ((u.get("date_applied") or (u.get("added_at") or "")[:10])
                                      for u in cv_uses) if d)
            rows.append({"sha256": sha, "name": names.get(sha),
                         "display_name": names.get(sha) or cv_uses[0].get("original_name"),
                         "first_used": days[0] if days else None,
                         "last_used": days[-1] if days else None,
                         "count": len({u["app_id"] for u in cv_uses}),
                         "uses": cv_uses,
                         "preview": {"app_id": cv_uses[0]["app_id"], "file": cv_uses[0]["file"]}})
        rows.sort(key=lambda r: (r["last_used"] or "", r["sha256"]), reverse=True)
        return {"cvs": rows}

    def rename_cv(self, sha: str, data: dict) -> dict:
        _only(data, ("name",))
        self.need_store()
        sha = (sha or "").lower()
        if not _SHA_RE.match(sha):
            raise ApiError(400, "not a SHA-256")
        name = _text(data.get("name"), "name", max_len=100).strip()
        with self.lock:
            new = self._file_settings_copy()
            if not self.has_file and self.override:
                new.data_folder = self.override
            names = dict(new.cv_names)
            if name:
                names[sha] = name
            else:
                names.pop(sha, None)
            new.cv_names = names
            clean = st.save(new, self.settings_file)
            self.file_settings, self.has_file = clean, True
            self.settings.cv_names = dict(clean.cv_names)
        self.reporter.schedule()
        return {"sha256": sha, "name": name or None}

    # ------------------------------------------------------------ settings

    def setup_state(self) -> dict:
        self._live_store()
        s = self.effective_settings()
        jobs, _closed = self.jobs()
        return {"configured": self.store is not None, "needs_setup": self.store is None,
                "setup_error": self.setup_error, "pages_url_error": self.pages_url_error,
                "data_folder": (str(self.store.root) if self.store is not None
                                else s.data_folder if self.has_settings
                                else str(st.default_data_folder())),
                "default_data_folder": str(st.default_data_folder()),
                "pages_url": s.pages_url, "jobs_dir": str(self.jobs_dir()),
                "jobs_loaded": jobs is not None}

    def settings_view(self) -> dict:
        self._live_store()
        s = self.effective_settings()
        jobs, closed = self.jobs()
        return {"configured": self.store is not None, "setup_error": self.setup_error,
                "pages_url_error": self.pages_url_error,
                "settings": {"data_folder": s.data_folder, "pages_url": s.pages_url,
                             "statuses": list(s.statuses), "stale_days": s.stale_days,
                             "jobs_data_dir": s.jobs_data_dir, "cv_names": dict(s.cv_names)},
                "data_folder_override": bool(self.override),
                "default_data_folder": str(st.default_data_folder()),
                "jobs_dir": str(self.jobs_dir()), "jobs_loaded": jobs is not None,
                "jobs_count": len(jobs or {}), "closed_count": len(closed or {}),
                "index_mode": (None if self.index is None else
                               "fts5" if self.index.fts else "like")}

    def _check_move(self, folder: Path) -> None:
        """A changed data folder: every existing name must fit Windows' path limit there.

        Checks the current data folder's names (about to be moved there) and the
        new folder's own names (already moved), each re-rooted at the new path.
        Only validates; the tracker never moves the folder (README "Moving the
        data folder"). Nothing is checked when the folder does not change."""
        old = self.store.root if self.store is not None else None
        same = old is not None and os.path.normcase(str(old)) == os.path.normcase(str(folder))
        if same:
            return
        try:
            sources = list(dict.fromkeys(p for p in (old, folder)
                                         if p is not None and p.is_dir()))
            storage.check_move_target(folder, sources)
        except storage.PathsTooLong as e:
            raise ApiError(400, str(e), code="paths_too_long", count=e.count,
                           longest=e.longest[1]) from None
        except storage.DataFolderError as e:
            raise ApiError(400, f"cannot check the data folder names, so the folder was "
                                f"not changed: {e}", code="invalid") from None
        except OSError as e:            # e.g. access denied: refuse, never a 500
            raise ApiError(400, f"cannot check the data folder names, so the folder was "
                                f"not changed: {e}", code="invalid") from None

    def put_settings(self, data: dict) -> dict:
        """Validate, check the data folder is usable, save, reopen. 400 on any bad value.

        The folder is created only here: on the first save (first-run setup) or
        when data_folder is sent (Save folder -> Use this folder), and only after
        every check passed. If making it or saving the settings then fails, the
        empty folders this call made are removed again (os.rmdir, never rmtree).
        """
        _only(data, SETTINGS_KEYS)
        for k in ("data_folder", "pages_url", "jobs_data_dir"):
            if k in data and not isinstance(data[k], str):
                raise ApiError(400, f"{k} must be text")
        with self.lock:
            new = self._file_settings_copy()
            if self.override and not self.has_file:
                # First save while running with --data-folder: that folder is the choice.
                new.data_folder = self.override
            for k, v in data.items():
                setattr(new, k, v)
            creating = "data_folder" in data or not self.has_file
            try:
                clean = st.validate(new)
                folder = Path(clean.data_folder)
                no_parent = creating and not folder.exists() and not folder.parent.is_dir()
            except OSError as e:
                # e.g. access denied on the new folder: refuse, never a 500.
                raise ApiError(400, f"cannot read that data folder, so the settings were not "
                                    f"changed: {e}", code="invalid") from None
            created: list[Path] = []
            if creating:
                clean.data_folder_ready = clean.data_folder
                if no_parent:
                    raise ApiError(400, f"the folder above {folder.name!r} does not exist: "
                                        f"{folder.parent}")
                self._check_move(folder)
                try:
                    created = storage.create_layout(folder)     # cleans up its own failure
                    Store(clean.data_folder, clock=self.clock, statuses=clean.statuses,
                          create=False)
                except (TrackerError, OSError) as e:
                    storage.remove_created(created)
                    raise ApiError(400, f"cannot use that data folder: {e}") from None
            try:
                clean = st.save(clean, self.settings_file)
            except OSError as e:
                storage.remove_created(created)
                raise ApiError(400, f"could not save the settings, so nothing was changed: {e}",
                               code="save_failed") from None
            except BaseException:
                storage.remove_created(created)
                raise
            self.file_settings, self.has_file = clean, True
            if "data_folder" in data:
                self.override = None
            self.settings = self.effective_settings()
        self.open_data()
        return self.settings_view()

    # ------------------------------------------------------------ marks, backup, exports

    def marks_plan(self, data: dict) -> dict:
        store = self.need_store()
        jobs, closed = self.jobs()
        plan = attention.plan_marks_import(data, store.list_all(), jobs, closed)
        return {"create": [{"job_id": c["job_id"], "status": c["status"], "date": c["date"],
                            "company": c["job"].get("company"), "title": c["job"].get("title")}
                           for c in plan["create"]],
                "skip": plan["skip"], "unknown": plan["unknown"], "jobs_loaded": jobs is not None}

    def marks_import(self, data: dict) -> dict:
        """Create Saved/Applied records; never changes existing ones, never fetches JDs."""
        store = self.need_store()
        jobs, closed = self.jobs()
        plan = attention.plan_marks_import(data, store.list_all(), jobs, closed)
        created, skipped = [], list(plan["skip"])
        for c in plan["create"]:
            try:
                rec = store.create_from_job(c["job"], status=c["status"],
                                            on=parse_day(c["date"]) if c["date"] else None,
                                            note="imported from the site's marks")
            except DuplicateApplication as e:
                skipped.append({"job_id": c["job_id"], "app_id": e.app_id,
                                "reason": "already tracked"})
                continue
            created.append({"job_id": c["job_id"], "app_id": rec["id"], "status": c["status"]})
            self.reindex(rec["id"])
        self.reporter.schedule()
        return {"created": created, "skipped": skipped, "unknown": plan["unknown"]}

    def backup(self) -> dict:
        store = self.need_store()
        with self._backup_lock:
            return make_backup(store.root, self.clock())

    def csv_export(self, include_jd: bool) -> bytes:
        store = self.need_store()
        recs = store.list_all()
        texts = ({r["id"]: jd_plain(store.read_jd(r["id"])) or "" for r in recs}
                 if include_jd else None)
        rows = attention.csv_rows(recs, include_jd=include_jd, jd_texts=texts)
        return ("\ufeff" + attention.csv_text(rows)).encode("utf-8", "replace")

    def ics_export(self) -> dict:
        store = self.need_store()
        text = attention.ics_text(store.list_all(), now=datetime.now(timezone.utc))
        path = store.root / ICS_FILE
        storage.atomic_write_bytes(path, text.encode("utf-8", "replace"))
        return {"file": ICS_FILE, "path": str(path), "events": text.count("BEGIN:VEVENT")}

    def rebuild(self) -> dict:
        store = self.need_store()
        counts = self.index.rebuild(store) if self.index is not None else {}
        self.reporter.schedule()
        return {"counts": counts}

    # ------------------------------------------------------------ page

    def page_csp(self, nonce: str) -> str:
        connect = ["'self'"]
        # Only a normalised https://host[:port], never the raw setting (a stale
        # settings file could hold user:pw@, a backslash or a quote).
        origin = st.pages_origin(self.settings.pages_url)
        if origin:
            connect.append(origin)
        return ("default-src 'self'; "
                f"script-src 'self' 'nonce-{nonce}'; "
                "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
                f"connect-src {' '.join(connect)}; frame-src blob:; object-src blob:; "
                "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")

    def token_ok(self, value: str | None) -> bool:
        return bool(value) and secrets.compare_digest(value.encode("utf-8", "replace"),
                                                      self.token.encode("utf-8"))


# ---------------------------------------------------------------- guard middleware

def internal_message(exc: BaseException) -> str:
    """What the page is told about an unexpected error: no exception text."""
    if isinstance(exc, OSError):
        return ("A file or folder in the data folder could not be read or written. If it "
                "is open in another program or still syncing, close it or wait, then try "
                "again. Details are in the tracker's terminal window.")
    return ("Something went wrong in the tracker. Details are in the tracker's terminal "
            "window.")


class GuardMiddleware:
    """Host / Origin / token checks, security headers and the catch-all 500 (pure ASGI)."""

    def __init__(self, app: Any, tracker: Tracker):
        self.app = app
        self.tracker = tracker

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        t = self.tracker
        headers = scope.get("headers") or []

        def values(name: bytes) -> list[str]:
            return [v.decode("latin-1") for k, v in headers if k.lower() == name]

        path = scope.get("path") or ""
        method = scope.get("method", "GET").upper()
        is_api = path == "/api" or path.startswith("/api/")
        safe = method in ("GET", "HEAD")
        hosts = values(b"host")
        origins = values(b"origin")
        tokens = values(TOKEN_HEADER.encode())
        error = None
        if len(hosts) != 1 or hosts[0].strip().lower() not in t.allowed_hosts:
            error = (403, "bad Host header: use http://127.0.0.1:%d/" % t.port, "bad_host")
        elif not safe and origins and (len(origins) != 1 or origins[0] not in t.allowed_origins):
            error = (403, "request from another site refused", "bad_origin")
        elif (is_api or not safe) and (len(tokens) != 1 or not t.token_ok(tokens[0])):
            error = (403, "missing or wrong X-Tracker-Token", "bad_token")
        if error is not None:
            status, message, code = error
            body = json.dumps({"error": message, "code": code}).encode()
            await send({"type": "http.response.start", "status": status,
                        "headers": [(b"content-type", b"application/json"),
                                    (b"content-length", str(len(body)).encode()),
                                    *API_HEADERS, *BASE_HEADERS]})
            await send({"type": "http.response.body", "body": body})
            return

        started = False

        async def send_with_headers(message: dict) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                hs = list(message.get("headers") or [])
                if is_api:
                    drop = {k for k, _ in API_HEADERS}
                    hs = [(k, v) for k, v in hs if k.lower() not in drop] + API_HEADERS
                present = {k.lower() for k, _ in hs}
                hs += [(k, v) for k, v in BASE_HEADERS if k not in present]
                message = {**message, "headers": hs}
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception as exc:
            # Anything no handler caught (e.g. an OSError from a file OneDrive
            # holds): log the traceback here, answer with a JSON 500 carrying the
            # same security headers. The exception text (it may hold paths) is
            # never sent to the page.
            log.error("unexpected error on %s %s", method, path, exc_info=exc)
            if started:                 # too late for a clean answer; uvicorn closes it
                raise
            body = json.dumps({"error": internal_message(exc), "code": "internal"}).encode()
            await send({"type": "http.response.start", "status": 500,
                        "headers": [(b"content-type", b"application/json"),
                                    (b"content-length", str(len(body)).encode()),
                                    *API_HEADERS, *BASE_HEADERS]})
            await send({"type": "http.response.body", "body": body})


# ---------------------------------------------------------------- routes

router = APIRouter()


def _t(request: Request) -> Tracker:
    return request.app.state.tracker


async def _json_call(request: Request, fn: Callable, *args: Any, required: bool = True,
                     limit: int = JSON_LIMIT) -> Any:
    data = await read_json(request, limit, required=required)
    return await run_in_threadpool(fn, *args, data)


@router.get("/api/setup-state")
def r_setup_state(request: Request):
    return _t(request).setup_state()


@router.get("/api/settings")
def r_settings(request: Request):
    return _t(request).settings_view()


@router.api_route("/api/settings", methods=["PUT", "POST"])
async def r_put_settings(request: Request):
    return await _json_call(request, _t(request).put_settings)


@router.get("/api/applications")
def r_list(request: Request):
    return _t(request).list_view()


@router.post("/api/applications", status_code=201)
async def r_create(request: Request):
    return await _json_call(request, _t(request).create)


@router.post("/api/applications/manual", status_code=201)
async def r_create_manual(request: Request):
    return await _json_call(request, _t(request).create_manual)


@router.get("/api/applications/{app_id}")
def r_get(app_id: str, request: Request):
    return _t(request).get_view(app_id)


@router.patch("/api/applications/{app_id}")
async def r_patch(app_id: str, request: Request):
    return await _json_call(request, _t(request).patch, app_id)


@router.delete("/api/applications/{app_id}")
def r_delete(app_id: str, request: Request):
    return _t(request).delete(app_id)


@router.post("/api/applications/{app_id}/status")
async def r_status(app_id: str, request: Request):
    return await _json_call(request, _t(request).set_status, app_id)


@router.post("/api/applications/{app_id}/snooze")
async def r_snooze(app_id: str, request: Request):
    return await _json_call(request, _t(request).snooze, app_id, required=False)


@router.post("/api/applications/{app_id}/link-job")
async def r_link(app_id: str, request: Request):
    return await _json_call(request, _t(request).link_job, app_id)


@router.put("/api/applications/{app_id}/jd")
async def r_put_jd(app_id: str, request: Request):
    return await _json_call(request, _t(request).put_jd, app_id)


@router.post("/api/applications/{app_id}/jd/fetch")
async def r_fetch_jd(app_id: str, request: Request):
    return await _json_call(request, _t(request).fetch_jd_for, app_id, required=False)


@router.post("/api/applications/{app_id}/files", status_code=201)
async def r_upload(app_id: str, request: Request):
    t = _t(request)
    t.need_store()
    fields, part = await read_upload(request)
    return await run_in_threadpool(t.add_file, app_id, fields, part)


@router.get("/api/applications/{app_id}/files/{name}")
def r_file(app_id: str, name: str, request: Request):
    path, entry = _t(request).file_for(app_id, name)
    original = storage.safe_filename(entry.get("original_name") or path.name)
    if path.suffix.lower() == ".pdf":
        return FileResponse(path, media_type="application/pdf", filename=original,
                            content_disposition_type="inline")
    return FileResponse(path, media_type="application/octet-stream", filename=original,
                        content_disposition_type="attachment")


@router.get("/api/applications/{app_id}/files/{name}/preview")
def r_preview(app_id: str, name: str, request: Request):
    return _t(request).preview_file(app_id, name)


@router.delete("/api/applications/{app_id}/files/{name}")
def r_remove_file(app_id: str, name: str, request: Request):
    return _t(request).remove_file(app_id, name)


@router.post("/api/applications/{app_id}/files/{name}/open")
def r_open_file(app_id: str, name: str, request: Request):
    return _t(request).open_file(app_id, name)


@router.post("/api/applications/{app_id}/open-folder")
def r_open_folder(app_id: str, request: Request):
    return _t(request).open_folder(app_id)


@router.post("/api/open-data-folder")
def r_open_data(request: Request):
    return _t(request).open_data_folder()


@router.post("/api/jd/preview")
async def r_jd_preview(request: Request):
    return await _json_call(request, _t(request).preview_jd)


@router.post("/api/cv/check")
async def r_check_cv(request: Request):
    t = _t(request)
    t.need_store()
    fields, part = await read_upload(request, MULTIPART_OVERHEAD)
    return await run_in_threadpool(t.check_cv, fields, part)


@router.get("/api/search")
def r_search(request: Request, q: str = "", limit: int = 50):
    # CV text is indexed but not searchable from the page: searching CVs is
    # T6, which the spec says to ask the user about first.
    return _t(request).search(q, limit)


@router.get("/api/attention")
def r_attention(request: Request):
    return _t(request).attention_view()


@router.get("/api/cvs")
def r_cvs(request: Request):
    return _t(request).cvs_view()


@router.put("/api/cvs/{sha}/name")
async def r_rename_cv(sha: str, request: Request):
    return await _json_call(request, _t(request).rename_cv, sha)


@router.post("/api/marks/plan")
async def r_marks_plan(request: Request):
    return await _json_call(request, _t(request).marks_plan)


@router.post("/api/marks/import")
async def r_marks_import(request: Request):
    return await _json_call(request, _t(request).marks_import)


@router.post("/api/backup")
def r_backup(request: Request):
    return _t(request).backup()


@router.get("/api/export/csv")
def r_csv(request: Request, include_jd: bool = False):
    t = _t(request)
    data = t.csv_export(include_jd)
    name = f"applications-{t.today().isoformat()}{'-with-jd' if include_jd else ''}.csv"
    return Response(data, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.post("/api/export/ics")
def r_ics(request: Request):
    return _t(request).ics_export()


@router.post("/api/index/rebuild")
def r_rebuild(request: Request):
    return _t(request).rebuild()


@router.post("/api/quit")
def r_quit(request: Request):
    t = _t(request)
    task = BackgroundTask(t.on_quit) if t.on_quit else None
    return JSONResponse({"ok": True, "message": "The tracker is stopping."}, background=task)


@router.get("/")
@router.get("/index.html")
def r_index(request: Request):
    t = _t(request)
    page = (t.site_dir / "index.html").read_text(encoding="utf-8")
    nonce = secrets.token_urlsafe(16)
    return Response(inject_config(page, t.token, nonce), media_type="text/html; charset=utf-8",
                    headers={"Cache-Control": "no-store",
                             "Content-Security-Policy": t.page_csp(nonce)})


@router.get("/data/{name}")
def r_data(name: str, request: Request):
    if name not in DATA_FILES:
        raise NotFound(name)
    path = _t(request).jobs_dir() / name
    if not path.is_file():
        raise NotFound(name)
    return FileResponse(path, media_type=DATA_FILES[name], headers={"Cache-Control": "no-cache"})


@router.get("/{name}")
def r_static(name: str, request: Request):
    t = _t(request)
    ext = Path(name).suffix.lower()
    if not _STATIC_RE.match(name) or ext not in STATIC_TYPES or name.lower() == "index.html":
        raise NotFound(name)
    path = t.site_dir / name
    if not path.is_file() or path.resolve().parent != t.site_dir.resolve():
        raise NotFound(name)
    return FileResponse(path, media_type=STATIC_TYPES[ext], headers={"Cache-Control": "no-cache"})


# ---------------------------------------------------------------- app factory

def _error(status: int, message: str, **extra: Any) -> JSONResponse:
    return JSONResponse({"error": message, **extra}, status_code=status,
                        headers={"Cache-Control": "no-store"})


def create_app(*, port: int, token: str, data_folder: str | None = None,
               home: str | Path | None = None, clock: Callable[[], datetime] = now_local,
               jd_fetch: Callable[[dict], dict] | None = None,
               cv_extract: Callable[[Path], tuple[str | None, str]] | None = None,
               opener: Callable[[Path], None] | None = None, report_delay: float = 1.0,
               on_quit: Callable[[], None] | None = None, site_dir: Path = SITE_DIR) -> FastAPI:
    """The tracker app. Only `port` and `token` are needed in real use."""
    if not token or len(token) < 16:
        raise ValueError("token must be a long random string")
    tracker = Tracker(port=port, token=token, data_folder=data_folder, home=home, clock=clock,
                      jd_fetch=jd_fetch, cv_extract=cv_extract, opener=opener,
                      report_delay=report_delay, on_quit=on_quit, site_dir=site_dir)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await run_in_threadpool(tracker.start)
        try:
            yield
        finally:
            await run_in_threadpool(tracker.stop)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
                  title="apptracker")
    app.state.tracker = tracker
    app.include_router(router)
    app.add_middleware(GuardMiddleware, tracker=tracker)

    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError):
        return _error(exc.status, exc.message, **exc.extra)

    @app.exception_handler(DuplicateApplication)
    async def _dup(_request: Request, exc: DuplicateApplication):
        return _error(409, str(exc), code="duplicate", app_id=exc.app_id, job_id=exc.job_id)

    @app.exception_handler(NotFound)
    async def _not_found(_request: Request, exc: NotFound):
        return _error(404, str(exc) or "not found", code="not_found")

    @app.exception_handler(FileInUse)
    async def _in_use(_request: Request, exc: FileInUse):
        return _error(409, str(exc), code="file_in_use")

    @app.exception_handler(UploadRejected)
    async def _rejected(_request: Request, exc: UploadRejected):
        status = 413 if "20 MB" in str(exc) else 415
        return _error(status, str(exc), code="upload_rejected")

    @app.exception_handler(TrackerError)
    async def _tracker_error(_request: Request, exc: TrackerError):
        return _error(400, str(exc), code="invalid")

    @app.exception_handler(ValueError)
    async def _value_error(_request: Request, exc: ValueError):
        return _error(400, str(exc), code="invalid")

    @app.exception_handler(RequestValidationError)
    async def _validation(_request: Request, exc: RequestValidationError):
        return _error(400, "invalid request parameters", code="invalid")

    @app.exception_handler(404)
    async def _starlette_404(_request: Request, exc: Exception):
        return _error(404, "not found", code="not_found")

    @app.exception_handler(405)
    async def _starlette_405(_request: Request, exc: Exception):
        return _error(405, "method not allowed", code="method")

    return app
