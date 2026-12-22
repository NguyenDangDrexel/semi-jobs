"""SmartRecruiters (public Posting API, no key) -- DISABLED until the user approves.

    GET https://api.smartrecruiters.com/v1/companies/{id}/postings?limit=100&offset=N[&country=us]
        -> {"offset", "limit", "totalFound", "content": [posting, ...]}

robots.txt (checked 2026-12-22) on api.smartrecruiters.com is

    User-agent: LinkedInBot
    Allow: /v1/companies/
    User-agent: *
    Disallow: /

so the endpoint is explicitly disallowed for us. Spec section 3: tell the
user before using it. fetch/validate refuse to run until ROBOTS_APPROVED is
set to True (a deliberate code change after the user says yes).

Field names follow SmartRecruiters' published docs (developers.smartrecruiters.com,
"List postings"); they could not be checked against a live response, so
re-check them and refresh the test fixture once the endpoint is approved.
The documented `country` query parameter is used as the server-side US filter.

Company keys: `slug` (the company identifier, e.g. BoschGroup).
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from ..http import HttpClient
from ..models import FetchResult, Job

ROBOTS_APPROVED = False
API = "https://api.smartrecruiters.com/v1/companies/{slug}/postings"
PAGE = 100
MAX_PAGES = 200          # 20,000 postings; a guard against a paging loop
US_COUNTRY = "us"

_US = {"us", "usa", "u.s.", "u.s.a.", "united states", "united states of america"}


class RobotsDisallowed(RuntimeError):
    pass


def _check_allowed() -> None:
    if not ROBOTS_APPROVED:
        raise RobotsDisallowed(
            "api.smartrecruiters.com robots.txt disallows all user agents except LinkedInBot; "
            "set scraper.sources.smartrecruiters.ROBOTS_APPROVED = True only after the user approves")


def _date(value: Any) -> date | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _location(loc: dict) -> str:
    if loc.get("fullLocation"):
        return str(loc["fullLocation"]).strip()
    parts = [str(loc.get(k) or "").strip() for k in ("city", "region")]
    country = str(loc.get("country") or "").strip()
    parts.append(country.upper() if len(country) == 2 else country)
    text = ", ".join(p for p in parts if p)
    if loc.get("remote"):
        text = f"Remote - {text}" if text else "Remote"
    return text


def parse(company: dict, data: Any) -> list[Job]:
    if not isinstance(data, dict) or not isinstance(data.get("content"), list):
        raise ValueError(f"unexpected SmartRecruiters response for {company.get('slug')!r}")
    slug = company["slug"]
    jobs: list[Job] = []
    for raw in data["content"]:
        if not isinstance(raw, dict):
            continue
        job_id = raw.get("id")
        title = (raw.get("name") or "").strip()
        if not job_id or not title:
            continue
        loc = raw.get("location") or {}
        country = str(loc.get("country") or "").strip() or None
        us = None if country is None else country.lower() in _US
        text = _location(loc)
        extra: dict[str, Any] = {}
        if raw.get("refNumber"):
            extra["ref_number"] = str(raw["refNumber"])
        jobs.append(Job(
            company=company["name"],
            category=company.get("category", ""),
            source_id=str(job_id),
            title=title,
            url=f"https://jobs.smartrecruiters.com/{slug}/{job_id}",
            locations=[text] if text else [],
            country=country.upper() if country and len(country) == 2 else country,
            us_structured=us,
            posted=_date(raw.get("releasedDate")),
            employment_type=((raw.get("typeOfEmployment") or {}).get("label") or None),
            extra=extra,
        ))
    return jobs


def _page(company: dict, http: HttpClient, offset: int, limit: int, country: str | None) -> dict:
    params: dict[str, Any] = {"limit": limit, "offset": offset}
    if country:
        params["country"] = country
    data = http.get_json(API.format(slug=company["slug"]), params=params)
    if not isinstance(data, dict):
        raise ValueError(f"unexpected SmartRecruiters response for {company.get('slug')!r}")
    return data


def _total(data: dict) -> int:
    value = data.get("totalFound")
    return value if isinstance(value, int) else len(data.get("content") or [])


def fetch(company: dict, http: HttpClient, max_pages: int | None = None) -> FetchResult:
    """All US postings (server-side `country=us` filter), plus the all-country total."""
    _check_allowed()
    total = _total(_page(company, http, 0, 1, None))
    jobs: list[Job] = []
    seen: set[str] = set()
    us_total = 0
    offset = 0
    for n in range(max_pages or MAX_PAGES):
        data = _page(company, http, offset, PAGE, US_COUNTRY)
        if n == 0:
            us_total = _total(data)
        batch = parse(company, data)
        if not data.get("content"):
            break
        for job in batch:
            if job.source_id not in seen:
                seen.add(job.source_id)
                jobs.append(job)
        offset += PAGE
        if offset >= us_total:
            break
    return FetchResult(jobs=jobs, total=total, us_total=us_total, info={"slug": company["slug"]})


def validate(company: dict, http: HttpClient) -> FetchResult:
    return fetch(company, http, max_pages=1)
