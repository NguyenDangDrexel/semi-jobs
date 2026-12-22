"""Greenhouse job boards (public Job Board API, no key).

    GET https://boards-api.greenhouse.io/v1/boards/{slug}/jobs  -> {"jobs": [...], "meta": {"total": N}}
    GET https://boards-api.greenhouse.io/v1/boards/{slug}       -> {"name": "<board name>", ...}

One request returns every posting. Greenhouse has no structured country, so
`country`/`us_structured` stay None and classify.py parses the location text.
robots.txt (checked 2026-12-22) only disallows /embed/.

Company keys: `slug` (the board token).
"""
from __future__ import annotations

import logging
from datetime import date, datetime
from typing import Any

from ..http import HttpClient
from ..models import FetchResult, Job

log = logging.getLogger(__name__)

API = "https://boards-api.greenhouse.io/v1/boards/{slug}"

# metadata entries whose value is the employment type (e.g. SambaNova "Employment Type": "Intern")
_TYPE_FIELDS = ("employment type", "job type", "time type", "commitment", "worker type")


def jobs_url(company: dict) -> str:
    return API.format(slug=company["slug"]) + "/jobs"


def get_board(company: dict, http: HttpClient) -> Any:
    """Raw jobs response. Raises HttpError (404 when there is no such board)."""
    return http.get_json(jobs_url(company))


def board_name(company: dict, http: HttpClient, data: Any = None) -> str | None:
    """The board's display name (one extra request); falls back to company_name in the jobs."""
    try:
        name = (http.get_json(API.format(slug=company["slug"])) or {}).get("name")
        if name:
            return str(name).strip()
    except Exception as exc:  # the name is only informational
        log.info("greenhouse board name for %s failed: %s", company.get("slug"), exc)
    for job in (data or {}).get("jobs") or []:
        if job.get("company_name"):
            return str(job["company_name"]).strip()
    return None


def _date(value: Any) -> date | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _employment_type(metadata: Any) -> str | None:
    for item in metadata or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("name", "")).strip().lower() in _TYPE_FIELDS:
            value = item.get("value")
            if isinstance(value, list):
                value = ", ".join(str(v) for v in value if v)
            if value:
                return str(value).strip()
    return None


def parse(company: dict, data: Any) -> list[Job]:
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise ValueError(f"unexpected Greenhouse response for {company.get('slug')!r}")
    jobs: list[Job] = []
    for raw in data["jobs"]:
        job_id = raw.get("id")
        title = (raw.get("title") or "").strip()
        if job_id is None or not title:
            continue
        loc_text = ((raw.get("location") or {}).get("name") or "").strip()
        locations = [p.strip() for p in loc_text.split(";") if p.strip()]
        extra: dict[str, Any] = {}
        if raw.get("requisition_id"):
            extra["requisition_id"] = str(raw["requisition_id"])
        if not raw.get("first_published") and raw.get("updated_at"):
            extra["updated_at"] = str(raw["updated_at"])   # informational only
        jobs.append(Job(
            company=company["name"],
            category=company.get("category", ""),
            source_id=str(job_id),
            title=title,
            url=raw.get("absolute_url") or f"https://job-boards.greenhouse.io/{company['slug']}/jobs/{job_id}",
            locations=locations,
            # Only first_published is a posting date. updated_at changes on
            # every edit, so it is never used as `posted` (old jobs would show
            # as New); without first_published the store falls back to first_seen.
            posted=_date(raw.get("first_published")),
            employment_type=_employment_type(raw.get("metadata")),
            extra=extra,
        ))
    return jobs


def to_result(company: dict, data: Any) -> FetchResult:
    jobs = parse(company, data)
    total = (data.get("meta") or {}).get("total")
    return FetchResult(jobs=jobs, total=total if isinstance(total, int) else len(jobs),
                       info={"slug": company["slug"]})


def fetch(company: dict, http: HttpClient) -> FetchResult:
    return to_result(company, get_board(company, http))


def validate(company: dict, http: HttpClient) -> FetchResult:
    # The jobs endpoint has no paging: the first page is everything.
    return fetch(company, http)
