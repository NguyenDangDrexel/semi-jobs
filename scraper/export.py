"""Writes site/data/ (SCRAPER_SPEC.md section 9).

- jobs.json:   {generated_at, counts, jobs: [record...]}; one job per line,
               compact, sorted by id; no descriptions.
- status.json: {generated_at, summary, companies: [entry...]}
- closed.json: {generated_at, jobs: [record + last_seen + closed_on]}, last 30 days
- feed.xml:    RSS 2.0 of the jobs that are new (posted / first seen in the last 7 days)

A jobs.json record:
    {id, company, category, title, url, location, state, location_uncertain,
     type, tags, posted, posted_label, first_seen, is_new}
A status.json company entry:
    {name, category, platform, manual, careers_url, source, ok, error,
     total, fetched, us, matched, full_time, interns, other, new,
     duration_s, last_success, last_run}
  ok: true / false (error holds the message) / null (manual, or not run yet).
  total: postings the source reported (all countries); fetched: postings
  returned; us: fetched postings in the US (or unknown location);
  matched/full_time/interns/other/new: postings on the site now.
"""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import date, datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit
from xml.sax.saxutils import escape, quoteattr

from scraper import http as http_mod
from scraper.classify import FULL_TIME, INTERN, JOB_TYPES, OTHER, TAG_GENERAL, TAG_NEW_GRAD
from scraper.store import atomic_write_text, compact, iso_now, parse_date, sanitize

log = logging.getLogger(__name__)

JOB_FIELDS = ("id", "company", "category", "title", "url", "location", "state",
              "location_uncertain", "type", "tags", "posted", "posted_label", "first_seen",
              "is_new")
CLOSED_FIELDS = JOB_FIELDS + ("last_seen", "closed_on")
BASE_GROUPS = ("A", "B", TAG_GENERAL)
STATUS_FIELDS = ("name", "category", "platform", "manual", "careers_url", "source", "ok", "error",
                 "total", "fetched", "us", "matched", "full_time", "interns", "other", "new",
                 "duration_s", "last_success", "last_run")
SOURCE_KEYS = ("host", "tenant", "site", "slug", "slugs", "adapter", "region", "id")
FEED_MAX_ITEMS = 500
JOBS_SIZE_WARN = 2_000_000    # bytes; spec: keep jobs.json under about 2 MB

_INVALID_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


# ---------------------------------------------------------------- records

def make_record(key: str, company: dict, job: Any, cls: Any) -> dict:
    """jobs.json record for a classified job (first_seen / is_new are added
    by the store when exporting). Strings are sanitized (no lone surrogates)."""
    return sanitize({
        "id": key,
        "company": company.get("name") or job.company,
        "category": company.get("category") or job.category or "",
        "title": job.title,
        "url": job.url,
        "location": cls.location,
        "state": cls.state,
        "location_uncertain": bool(cls.location_uncertain),
        "type": cls.type,
        "tags": list(cls.tags),
        "posted": job.posted.isoformat() if job.posted else None,
        "posted_label": job.posted_label or "",
    })


def _ordered(rec: dict, fields: Iterable[str]) -> dict:
    return {f: rec.get(f) for f in fields}


def counts(jobs: list[dict]) -> dict:
    by_type = {t: 0 for t in JOB_TYPES}
    by_group = {g: 0 for g in BASE_GROUPS}
    new = new_grad = 0
    for j in jobs:
        by_type[j.get("type") or FULL_TIME] = by_type.get(j.get("type") or FULL_TIME, 0) + 1
        for tag in j.get("tags") or []:
            if tag != TAG_NEW_GRAD:
                by_group[tag] = by_group.get(tag, 0) + 1
        new += bool(j.get("is_new"))
        new_grad += TAG_NEW_GRAD in (j.get("tags") or [])
    return {"total": len(jobs), "new": new, "new_grad": new_grad,
            "by_type": by_type, "by_group": by_group}


def _lines_payload(head: dict, rows: list[dict]) -> str:
    """{...head..., "jobs":[ one row per line ]} -- valid JSON, small diffs."""
    parts = [f"{json.dumps(k)}:{compact(v)}" for k, v in head.items()]
    body = ",\n".join(compact(r) for r in rows)
    jobs = "[\n" + body + "\n]" if rows else "[]"
    return "{" + ",".join(parts) + ',\n"jobs":' + jobs + "}\n"


def jobs_payload(jobs: list[dict], now: datetime | None = None) -> dict:
    rows = sorted((_ordered(j, JOB_FIELDS) for j in jobs), key=lambda r: str(r["id"]))
    return {"generated_at": iso_now(now), "counts": counts(rows), "jobs": rows}


def write_jobs(path: str | Path, jobs: list[dict], now: datetime | None = None) -> dict:
    payload = jobs_payload(jobs, now)
    head = {"generated_at": payload["generated_at"], "counts": payload["counts"]}
    text = _lines_payload(head, payload["jobs"])
    size = len(text.encode("utf-8", errors="replace"))
    if size > JOBS_SIZE_WARN:
        log.warning("%s is %.2f MB (over the ~2 MB budget, %d jobs)", path, size / 1e6,
                    len(payload["jobs"]))
    atomic_write_text(path, text)
    return payload


def write_closed(path: str | Path, closed: list[dict], now: datetime | None = None) -> None:
    rows = [_ordered(j, CLOSED_FIELDS) for j in closed]
    rows.sort(key=lambda r: str(r["id"]))
    rows.sort(key=lambda r: r["closed_on"] or "", reverse=True)
    atomic_write_text(path, _lines_payload({"generated_at": iso_now(now)}, rows))


# ---------------------------------------------------------------- status

def careers_url(company: dict, info: dict | None = None) -> str | None:
    info = info or {}
    url = company.get("careers_url") or info.get("careers_url") or info.get("board_url")
    if url:
        return url
    if company.get("platform") == "workday" and company.get("host"):
        site = company.get("site")
        if isinstance(site, list):
            site = site[0] if site else ""
        return f"https://{company['host']}/{site or ''}".rstrip("/")
    return None


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def company_status(company: dict, *, ok: bool | None, error: str | None = None,
                   info: dict | None = None, total: int | None = None,
                   fetched: int | None = None, us: int | None = None,
                   duration_s: float | None = None, last_success: str | None = None,
                   last_run: str | None = None) -> dict:
    """One status.json entry. matched/full_time/interns/other/new are filled
    from the exported jobs by build_status()."""
    platform = company.get("platform")
    source = {k: company[k] for k in SOURCE_KEYS if company.get(k) not in (None, "", [])}
    for k, v in (info or {}).items():
        if v is not None:
            source[k] = v
    return {
        "name": company.get("name"),
        "category": company.get("category"),
        "platform": platform,
        "manual": platform == "manual",
        "careers_url": careers_url(company, info),
        "source": sanitize(_jsonable(source)),
        "ok": ok,
        "error": sanitize(error),
        "total": total,
        "fetched": fetched,
        "us": us,
        "matched": None, "full_time": None, "interns": None, "other": None, "new": None,
        "duration_s": round(duration_s, 1) if duration_s is not None else None,
        "last_success": last_success,
        "last_run": last_run,
    }


def build_status(entries: list[dict], jobs: list[dict], now: datetime | None = None) -> dict:
    """status.json payload; per-company job counts come from `jobs` (what the
    site shows), so they stay right for companies that were not run."""
    per: dict[str, dict[str, int]] = {}
    for j in jobs:
        c = per.setdefault(j.get("company"), {"matched": 0, "full_time": 0, "interns": 0,
                                               "other": 0, "new": 0})
        c["matched"] += 1
        c["full_time"] += j.get("type") == FULL_TIME
        c["interns"] += j.get("type") == INTERN
        c["other"] += j.get("type") == OTHER
        c["new"] += bool(j.get("is_new"))
    out = []
    for e in entries:
        e = {f: e.get(f) for f in STATUS_FIELDS}
        if e.get("platform") == "manual":
            e["manual"] = True
        else:
            e["manual"] = False
            e.update(per.get(e["name"], {"matched": 0, "full_time": 0, "interns": 0,
                                         "other": 0, "new": 0}))
        out.append(e)
    summary = {
        "companies": len(out),
        "ok": sum(e["ok"] is True for e in out),
        "failed": sum(e["ok"] is False for e in out),
        "manual": sum(bool(e["manual"]) for e in out),
        "not_run": sum(e["ok"] is None and not e["manual"] for e in out),
        "jobs": len(jobs),
    }
    return {"generated_at": iso_now(now), "summary": summary, "companies": out}


def write_status(path: str | Path, status: dict) -> None:
    atomic_write_text(path, json.dumps(status, indent=1, ensure_ascii=False, default=str) + "\n")


# ---------------------------------------------------------------- feed

def default_site_url() -> str:
    """SEMI_JOBS_SITE_URL, else the GitHub Pages URL of http.REPO_URL."""
    env = os.environ.get("SEMI_JOBS_SITE_URL")
    if env:
        return env.rstrip("/") + "/"
    parts = urlsplit(http_mod.REPO_URL)
    segs = [s for s in parts.path.split("/") if s]
    if parts.netloc.lower() == "github.com" and len(segs) >= 2:
        return f"https://{segs[0].lower()}.github.io/{segs[1]}/"
    return http_mod.REPO_URL.rstrip("/") + "/"


def _x(value: Any) -> str:
    return escape(_INVALID_XML.sub("", str(value if value is not None else "")))


def _rfc822(d: date | datetime) -> str:
    if not isinstance(d, datetime):
        d = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
    elif d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return format_datetime(d.astimezone(timezone.utc), usegmt=True)


def rss(jobs: list[dict], now: datetime | None = None, site_url: str | None = None) -> str:
    """RSS 2.0 of the jobs flagged is_new, newest first."""
    now = now or datetime.now(timezone.utc)
    site = site_url or default_site_url()
    if not site.endswith("/"):
        site += "/"
    new = [j for j in jobs if j.get("is_new")]

    def when(j: dict) -> date:
        return parse_date(j.get("posted")) or parse_date(j.get("first_seen")) or now.date()

    new.sort(key=lambda j: str(j.get("id")))
    new.sort(key=when, reverse=True)
    items = []
    for j in new[:FEED_MAX_ITEMS]:
        tags = ", ".join(j.get("tags") or [])
        desc = " | ".join(str(p) for p in (j.get("company"), j.get("location") or "Location n/a",
                                           j.get("type"), tags) if p)
        cats = "".join(f"<category>{_x(t)}</category>" for t in j.get("tags") or [])
        items.append(
            "<item>"
            f"<title>{_x(j.get('title'))} - {_x(j.get('company'))}</title>"
            f"<link>{_x(j.get('url'))}</link>"
            f"<guid isPermaLink=\"false\">{_x(j.get('id'))}</guid>"
            f"<pubDate>{_rfc822(when(j))}</pubDate>"
            f"<description>{_x(desc)}</description>"
            f"{cats}"
            "</item>")
    head = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">\n<channel>\n'
        "<title>semi-jobs: new US semiconductor openings</title>\n"
        f"<link>{_x(site)}</link>\n"
        f"<atom:link href={quoteattr(site + 'data/feed.xml')} rel=\"self\" "
        "type=\"application/rss+xml\"/>\n"
        "<description>US process/device/MEMS and thermal/CFD/packaging openings posted in "
        "the last 7 days, from the companies' own career sites.</description>\n"
        "<language>en-us</language>\n"
        f"<lastBuildDate>{_rfc822(now)}</lastBuildDate>\n"
    )
    return head + "".join(i + "\n" for i in items) + "</channel>\n</rss>\n"


def write_feed(path: str | Path, jobs: list[dict], now: datetime | None = None,
               site_url: str | None = None) -> None:
    atomic_write_text(path, rss(jobs, now, site_url))


# ---------------------------------------------------------------- all

def write_all(data_dir: str | Path, *, jobs: list[dict], closed: list[dict], status: dict,
              now: datetime | None = None, site_url: str | None = None) -> dict[str, Path]:
    """Write the four files into data_dir; returns their paths."""
    data_dir = Path(data_dir)
    paths = {name: data_dir / name for name in
             ("jobs.json", "status.json", "closed.json", "feed.xml")}
    write_jobs(paths["jobs.json"], jobs, now)
    write_closed(paths["closed.json"], closed, now)
    write_feed(paths["feed.xml"], jobs, now, site_url)
    write_status(paths["status.json"], status)
    return paths
