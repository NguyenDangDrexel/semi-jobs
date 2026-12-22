"""Ashby job boards (public Job Posting API, no key).

    GET https://api.ashbyhq.com/posting-api/job-board/{slug}  -> {"jobs": [...], "apiVersion": "1"}

One request returns every posting (with descriptions; we keep none of them).
Each posting and each `secondaryLocations[]` entry may carry
`address.postalAddress.addressCountry` ("United States", "United States of
America", "Canada", ...), used for `country`/`us_structured`.
robots.txt (checked 2026-12-22): api.ashbyhq.com serves none (HTTP 401), so
nothing is disallowed; Ashby documents this API for public job boards.

Company keys: `slug` (the job board name, as in jobs.ashbyhq.com/<slug>).
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any
from urllib.parse import urlsplit

from ..http import HttpClient
from ..models import FetchResult, Job

API = "https://api.ashbyhq.com/posting-api/job-board/{slug}"

_US = {"us", "usa", "u.s.", "u.s.a.", "united states", "united states of america"}


def board_url(company: dict) -> str:
    return API.format(slug=company["slug"])


def get_board(company: dict, http: HttpClient) -> Any:
    """Raw board response. Raises HttpError (404 when there is no such board)."""
    return http.get_json(board_url(company))


def board_name(company: dict, http: HttpClient, data: Any = None) -> str | None:
    """The posting API does not return the organization's name."""
    return None


def _date(value: Any) -> date | None:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).date()
    except ValueError:
        return None


def _address_country(obj: Any) -> str | None:
    if not isinstance(obj, dict):
        return None
    postal = (obj.get("address") or {}).get("postalAddress") or {}
    country = postal.get("addressCountry") if isinstance(postal, dict) else None
    return country.strip() if isinstance(country, str) and country.strip() else None


def _id_from_url(url: str) -> str | None:
    parts = [p for p in urlsplit(url or "").path.split("/") if p]
    # https://jobs.ashbyhq.com/<board>/<job id>[/application]
    if len(parts) >= 2:
        return parts[1]
    return None


def _country(countries: list[str | None]) -> tuple[str | None, bool | None]:
    """(Job.country, Job.us_structured) from one entry per location (None when
    that location has no country).

    Any US location -> US. Every location in a known non-US country -> not
    US. Otherwise (some location without a country, none US) both stay None
    and classify.py decides from the location text; Job.country must be None
    then, because classify treats it as the verdict when the text is unknown.
    """
    for c in countries:
        if c and c.lower() in _US:
            return c, True
    if countries and all(countries):
        return countries[0], False
    return None, None


def parse(company: dict, data: Any) -> list[Job]:
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise ValueError(f"unexpected Ashby response for {company.get('slug')!r}")
    jobs: list[Job] = []
    for raw in data["jobs"]:
        if not isinstance(raw, dict) or raw.get("isListed") is False:
            continue
        url = raw.get("jobUrl") or ""
        job_id = raw.get("id") or _id_from_url(url)
        title = (raw.get("title") or "").strip()
        if not job_id or not title:
            continue
        locations: list[str] = []
        countries: list[str | None] = []
        primary = (raw.get("location") or "").strip()
        if primary or _address_country(raw):
            locations.append(primary)
            countries.append(_address_country(raw))
        for sec in raw.get("secondaryLocations") or []:
            if not isinstance(sec, dict):
                continue
            locations.append((sec.get("location") or "").strip())
            countries.append(_address_country(sec))
        country, us = _country(countries)
        extra: dict[str, Any] = {}
        if raw.get("workplaceType"):
            extra["workplace_type"] = raw["workplaceType"]
        if country is None and any(countries):
            extra["countries"] = [c for c in countries if c]
        jobs.append(Job(
            company=company["name"],
            category=company.get("category", ""),
            source_id=str(job_id),
            title=title,
            url=url or f"https://jobs.ashbyhq.com/{company['slug']}/{job_id}",
            locations=[loc for loc in locations if loc],
            country=country,
            us_structured=us,
            posted=_date(raw.get("publishedAt")),
            employment_type=(raw.get("employmentType") or None),
            extra=extra,
        ))
    return jobs


def to_result(company: dict, data: Any) -> FetchResult:
    jobs = parse(company, data)
    return FetchResult(jobs=jobs, total=len(jobs), info={"slug": company["slug"]})


def fetch(company: dict, http: HttpClient) -> FetchResult:
    return to_result(company, get_board(company, http))


def validate(company: dict, http: HttpClient) -> FetchResult:
    # One request returns every posting.
    return fetch(company, http)
