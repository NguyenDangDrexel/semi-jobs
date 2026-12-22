"""Platform adapters, one module per platform.

Contract every adapter module follows:

    def fetch(company: dict, http: HttpClient) -> FetchResult
        All current postings for one company (US-only when the platform can
        filter server-side). Raises on failure; the pipeline catches it.

    def validate(company: dict, http: HttpClient) -> FetchResult
        First page only, for `python -m scraper --validate`: fills total and
        us_total; jobs may hold just that first page.

    def fetch_details(company: dict, job: Job, http: HttpClient) -> dict   (optional)
        Extra per-job data (exact posted date, time type ...). Called by the
        pipeline only for jobs that passed the role filter and were never
        seen before; the result is cached in state and applied with
        apply_details().

    def apply_details(job: Job, details: dict) -> None                     (optional)
        Update a Job in place from cached details.

`company` is one entry of config/companies.yaml as a dict.
"""
from __future__ import annotations

import importlib
from types import ModuleType

PLATFORMS = ("workday", "greenhouse", "lever", "ashby", "smartrecruiters", "auto")


def get_adapter(platform: str, company: dict | None = None) -> ModuleType:
    """Adapter module for a platform. `custom` loads sources/<adapter>.py."""
    if platform == "custom":
        name = (company or {}).get("adapter")
        if not name:
            raise ValueError("platform: custom needs an 'adapter' module name")
        return importlib.import_module(f"scraper.sources.{name}")
    if platform not in PLATFORMS:
        raise ValueError(f"unknown platform {platform!r}")
    return importlib.import_module(f"scraper.sources.{platform}")
