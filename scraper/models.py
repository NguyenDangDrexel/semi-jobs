"""Normalized records shared by every part of the scraper."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any


@dataclass
class Job:
    """One posting as an adapter returns it, before classification.

    Adapters fill these fields from the platform's response. They never
    classify (no US decision, no role tags): that is classify.py's job.
    """

    company: str
    category: str                      # chipmakers | equipment_eda | packaging_test | startups
    source_id: str                     # stable id within the company (Workday: requisition id)
    title: str
    url: str                           # public apply/detail page
    locations: list[str] = field(default_factory=list)
    country: str | None = None         # structured country if the platform gives one, else None
    us_structured: bool | None = None  # True/False when a structured field (facet, country code) decided it
    posted: date | None = None
    posted_label: str = ""             # raw label, e.g. "Posted 3 Days Ago"
    employment_type: str | None = None # raw, e.g. "Full time", "Intern", "FullTime"
    extra: dict[str, Any] = field(default_factory=dict)  # adapter-specific (e.g. workday externalPath)

    @property
    def key(self) -> str:
        return f"{self.company}:{self.source_id}"


@dataclass
class FetchResult:
    """What an adapter's fetch() returns for one company."""

    jobs: list[Job]
    total: int = 0          # postings the source reported (all countries)
    us_total: int | None = None  # postings after the source-side US filter, if one was applied
    info: dict[str, Any] = field(default_factory=dict)  # e.g. resolved slug/site, for status.json
