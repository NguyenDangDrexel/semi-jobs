"""Lever job boards (public postings API, no key).

    GET https://api.lever.co/v0/postings/{slug}?mode=json      -> [posting, ...]
    GET https://api.eu.lever.co/v0/postings/{slug}?mode=json   (company `region: eu`)

One request returns every posting. Each posting has an ISO-2 `country`
(e.g. "US", "GB") for its primary location; `categories.allLocations` lists
all locations. robots.txt (checked 2026-12-22): `Allow: /`, `Crawl-delay: 1`,
so requests to Lever are spaced at least CRAWL_DELAY seconds apart here (on
top of http.py's 0.5 s per-host limit).

Company keys: `slug`, optional `region: eu`.
"""
from __future__ import annotations

import threading
import time
from datetime import date, datetime, timezone
from typing import Any

from ..http import HttpClient
from ..models import FetchResult, Job

HOSTS = {"global": "https://api.lever.co", "us": "https://api.lever.co", "eu": "https://api.eu.lever.co"}
CRAWL_DELAY = 1.0   # seconds, from api.lever.co/robots.txt

_pace_lock = threading.Lock()
_last_request = 0.0
_sleep = time.sleep
_clock = time.monotonic

_US = {"us", "usa", "u.s.", "u.s.a.", "united states", "united states of america"}


def _pace() -> None:
    """Honor Lever's Crawl-delay across all Lever companies in this process."""
    global _last_request
    with _pace_lock:
        wait = _last_request + CRAWL_DELAY - _clock()
        if wait > 0:
            _sleep(wait)
        _last_request = _clock()


def postings_url(company: dict) -> str:
    region = str(company.get("region") or "global").strip().lower()
    if region not in HOSTS:
        raise ValueError(f"unknown Lever region {company.get('region')!r} (use 'eu' or leave it out)")
    return f"{HOSTS[region]}/v0/postings/{company['slug']}?mode=json"


def get_board(company: dict, http: HttpClient) -> Any:
    """Raw postings list. Raises HttpError (404 when there is no such board)."""
    _pace()
    return http.get_json(postings_url(company))


def board_name(company: dict, http: HttpClient, data: Any = None) -> str | None:
    """Lever's postings API does not return the company name."""
    return None


def _date_ms(value: Any) -> date | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc).date()
    except (OverflowError, OSError, ValueError):
        return None


def _country(raw: dict, locations: list[str]) -> tuple[str | None, bool | None]:
    """(Job.country, Job.us_structured).

    `country` describes the primary location only. With several locations and
    a non-US primary, one of the others may be in the US, so both stay None
    and classify.py decides from the location text (unknown -> kept, flagged).
    Job.country must then be None too: classify treats it as the verdict when
    no location text is recognised.
    """
    country = (raw.get("country") or "").strip() or None
    if not country:
        return None, None
    if country.lower() in _US:
        return country, True
    if len(locations) <= 1:
        return country, False
    return None, None


def parse(company: dict, data: Any) -> list[Job]:
    if isinstance(data, dict):  # error bodies look like {"ok": false, "error": "..."}
        raise ValueError(f"Lever error for {company.get('slug')!r}: {data.get('error') or data}")
    if not isinstance(data, list):
        raise ValueError(f"unexpected Lever response for {company.get('slug')!r}")
    jobs: list[Job] = []
    for raw in data:
        if not isinstance(raw, dict):
            continue
        job_id = raw.get("id")
        title = (raw.get("text") or "").strip()
        if not job_id or not title:
            continue
        cats = raw.get("categories") or {}
        locations = [str(x).strip() for x in (cats.get("allLocations") or []) if str(x).strip()]
        if not locations and (cats.get("location") or "").strip():
            locations = [cats["location"].strip()]
        country, us = _country(raw, locations)
        extra: dict[str, Any] = {}
        if raw.get("workplaceType"):
            extra["workplace_type"] = raw["workplaceType"]
        if country is None and (raw.get("country") or "").strip():
            extra["primary_country"] = raw["country"].strip()
        jobs.append(Job(
            company=company["name"],
            category=company.get("category", ""),
            source_id=str(job_id),
            title=title,
            url=raw.get("hostedUrl") or f"https://jobs.lever.co/{company['slug']}/{job_id}",
            locations=locations,
            country=country,
            us_structured=us,
            posted=_date_ms(raw.get("createdAt")),
            employment_type=(cats.get("commitment") or "").strip() or None,
            extra=extra,
        ))
    return jobs


def to_result(company: dict, data: Any) -> FetchResult:
    jobs = parse(company, data)
    info = {"slug": company["slug"]}
    if company.get("region"):
        info["region"] = company["region"]
    return FetchResult(jobs=jobs, total=len(jobs), info=info)


def fetch(company: dict, http: HttpClient) -> FetchResult:
    return to_result(company, get_board(company, http))


def validate(company: dict, http: HttpClient) -> FetchResult:
    # One request returns every posting.
    return fetch(company, http)
