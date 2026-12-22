"""Workday adapter (SCRAPER_SPEC.md section 6, "Workday").

List:    POST https://{host}/wday/cxs/{tenant}/{site}/jobs
         body {"appliedFacets": {...}, "limit": 20, "offset": N, "searchText": ""}
Detail:  GET  https://{host}/wday/cxs/{tenant}/{site}{externalPath}
Job URL: https://{host}/en-US/{site}{externalPath}

Behaviour seen on live tenants (2026-12), which shaped this module:
- `total` is only reliable on the first page (later pages often say 0), so the
  first page's value is kept.
- `limit` above 20 is rejected with HTTP 400.
- Some tenants cap `total` at exactly 2000 (NVIDIA, Applied Materials). Past
  offset 2000 they wrap around and serve page one again, so a query whose
  total is 2000 cannot be paged completely: it is split by another facet.
  Other tenants report and serve more than 2000 (Micron, 3000+).
- The real size of a capped query is the largest sum of a non-location facet
  (jobFamilyGroup, timeType, ...): those hold one value per posting, and on
  every uncapped tenant checked their sum equals `total` exactly. Location
  facets are skipped because a posting with several locations counts once per
  location.
- If paging and splitting still miss more than a page of postings, fetch()
  raises, so the pipeline marks the company failed and closes nothing.
- The country facet's name differs per tenant (Country, Location_Country,
  locationCountry, locationHierarchy1, ...) and is often nested inside
  `locationMainGroup`, so it is found by descriptor, recursively.
- `bulletFields` usually starts with the requisition id, but some tenants put
  a label first ("Spotlight Job", "Regular", "Fixed Term Employee (...)"), so
  the first id-like entry is used.

robots.txt (checked 2026-12-22 on all 17 configured Workday hosts): every
host allows /wday/cxs/. They disallow only /refreshFacet/ plus a few unused
sites (NVIDIA /NVIDIAExternalCareerSiteResearch/, /NVIDIARecruitAds/,
/talentcommunity/; Marvell /MarvellCareers2/; Cadence /addl_jobs/).

Company keys: host, tenant, site (string or list of sites, merged and deduped
by requisition id), and optional `facets`: {facetParameter: [descriptor, ...]}
to narrow a shared site (e.g. Samsung's hiringCompany). Descriptors are
matched by text on the first page, resolved to ids and applied together with
the US facet; a descriptor that is not found raises.

The adapter never classifies. When the US facet was applied, jobs get
country="United States" and us_structured=True; otherwise location text is
left for classify.py.
"""
from __future__ import annotations

import logging
import math
import re
from datetime import date, timedelta
from typing import Any, Iterable

from scraper.http import HttpClient
from scraper.models import FetchResult, Job

log = logging.getLogger(__name__)

PAGE_LIMIT = 20                 # Workday rejects larger pages
CAPPED_TOTAL = 2000             # a first-page total of exactly this means "capped"
MAX_PAGES = 1000                # safety stop per query (20,000 postings)
MAX_SPLIT_DEPTH = 2             # facet splits nested at most this deep
US_DESCRIPTORS = {"united states of america", "united states", "usa", "us"}
US_COUNTRY = "United States"
# Facets never used for the US filter (a location literally named "United
# States" in the per-site list would hide every other US site) or for splits.
NOT_COUNTRY_FACETS = {"locations"}
NOT_SPLIT_FACETS = {"distance"}
# Facet names containing these are location-like: a posting can have several
# values, so their counts are not used to estimate a query's real size.
LOCATION_HINTS = ("location", "country", "region", "state", "province",
                  "hierarchy", "city", "distance")


class WorkdayIncomplete(RuntimeError):
    """Paging and splitting could not reach every posting. Raised so the
    pipeline marks the company failed instead of closing the missing jobs."""

LIST_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json",
    "Accept-Language": "en-US",
}
DETAIL_HEADERS = {"Accept": "application/json", "Accept-Language": "en-US"}

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.#/\-]{0,39}$")
_DAYS_AGO_RE = re.compile(r"posted\s+(\d+)\s*(\+?)\s*days?\s+ago", re.I)


# ---------------------------------------------------------------- helpers

def sites_of(company: dict) -> list[str]:
    """`site` may be a string or a list (e.g. KLA: [Search, UR])."""
    site = company.get("site")
    if isinstance(site, str):
        sites = [site]
    elif isinstance(site, (list, tuple)):
        sites = [str(s) for s in site]
    else:
        sites = []
    sites = [s.strip().strip("/") for s in sites if s and str(s).strip()]
    if not sites:
        raise ValueError(f"{company.get('name')}: workday company needs 'site'")
    return sites


def _host_tenant(company: dict) -> tuple[str, str]:
    host = str(company.get("host") or "").strip().lower()
    host = re.sub(r"^https?://", "", host).strip("/")
    tenant = str(company.get("tenant") or "").strip()
    if not host or not tenant:
        raise ValueError(f"{company.get('name')}: workday company needs 'host' and 'tenant'")
    return host, tenant


def list_url(host: str, tenant: str, site: str) -> str:
    return f"https://{host}/wday/cxs/{tenant}/{site}/jobs"


def detail_url(host: str, tenant: str, site: str, external_path: str) -> str:
    return f"https://{host}/wday/cxs/{tenant}/{site}{external_path}"


def job_url(host: str, site: str, external_path: str) -> str:
    return f"https://{host}/en-US/{site}{external_path}"


def parse_posted(label: str | None, today: date) -> date | None:
    """'Posted Today' / 'Posted Yesterday' / 'Posted N Days Ago' -> date.

    'Posted 30+ Days Ago' and anything unrecognized -> None.
    """
    text = (label or "").strip().lower()
    if not text:
        return None
    if "today" in text:
        return today
    if "yesterday" in text:
        return today - timedelta(days=1)
    m = _DAYS_AGO_RE.search(text)
    if m and not m.group(2):
        return today - timedelta(days=int(m.group(1)))
    return None


def requisition_id(posting: dict) -> str:
    """Requisition id from bulletFields, else the externalPath.

    Prefers the first id-like bullet (no spaces, has a digit) that also
    appears in the externalPath; then the first id-like bullet.
    """
    path = posting.get("externalPath") or ""
    bullets = [str(b).strip() for b in posting.get("bulletFields") or [] if b]
    idlike = [b for b in bullets if _ID_RE.match(b) and any(c.isdigit() for c in b)]
    for b in idlike:
        if b in path:
            return b
    if idlike:
        return idlike[0]
    return path


def _flatten(facets: Iterable[dict] | None) -> list[tuple[str, list[dict]]]:
    """[(facetParameter, leaf values)] for every facet, descending into
    groups such as locationMainGroup whose values are facets themselves."""
    out: list[tuple[str, list[dict]]] = []
    for facet in facets or []:
        if not isinstance(facet, dict):
            continue
        values = [v for v in facet.get("values") or [] if isinstance(v, dict)]
        groups = [v for v in values if "values" in v]
        leaves = [v for v in values if "values" not in v]
        if leaves:
            out.append((str(facet.get("facetParameter") or ""), leaves))
        if groups:
            out.extend(_flatten(groups))
    return out


def find_us_facet(facets: Iterable[dict] | None) -> tuple[str, str, int] | None:
    """(facetParameter, value id, count) of the United States value.

    Searches recursively. When several facets have a US value, the one with
    the largest count wins (a country facet covers more than a single site).
    The per-site `locations` facet is never used.
    """
    best: tuple[str, str, int] | None = None
    for param, leaves in _flatten(facets):
        if not param or param in NOT_COUNTRY_FACETS:
            continue
        for v in leaves:
            desc = str(v.get("descriptor") or "").strip().lower()
            if desc in US_DESCRIPTORS and v.get("id"):
                count = int(v.get("count") or 0)
                if best is None or count > best[2]:
                    best = (param, str(v["id"]), count)
    return best


def is_location_facet(param: str) -> bool:
    p = param.lower()
    return any(h in p for h in LOCATION_HINTS)


def estimate_total(data: dict, exclude: Iterable[str] = ()) -> int:
    """Real number of postings behind a first page.

    `total`, or more when Workday capped it: the largest count sum of a
    non-location facet (one value per posting). Facets in `exclude` (the
    applied ones, whose counts ignore their own filter) are skipped.
    """
    total = int(data.get("total") or 0)
    exclude = set(exclude)
    best = total
    for param, leaves in _flatten(data.get("facets")):
        if not param or param in exclude or is_location_facet(param):
            continue
        best = max(best, sum(int(v.get("count") or 0) for v in leaves))
    return best


def reported_total(data: dict, exclude: Iterable[str] = ()) -> int:
    """First-page total, replaced by the estimate when it is the 2000 cap."""
    total = int(data.get("total") or 0)
    return estimate_total(data, exclude) if total == CAPPED_TOTAL else total


def choose_split_facet(facets: Iterable[dict] | None, exclude: Iterable[str],
                       expected: int) -> tuple[str, list[dict]] | None:
    """Facet to split a too-large query by.

    `expected` is the query's estimated real size. In order of preference:
    a facet whose counts sum to at least `expected` (covers every posting),
    then one whose every value is under the cap, then a non-location facet
    (one value per posting, so a full sum really means full coverage), then
    the fewest pages. If no facet covers, the largest coverage wins; the
    caller checks the result and raises if postings are still missing.
    """
    exclude = set(exclude) | NOT_SPLIT_FACETS
    best = None
    best_key = None
    for param, leaves in _flatten(facets):
        if not param or param in exclude:
            continue
        values = [v for v in leaves if v.get("id") and int(v.get("count") or 0) > 0]
        if len(values) < 2:
            continue
        counts = [int(v["count"]) for v in values]
        covers = sum(counts) >= expected
        under_cap = max(counts) < CAPPED_TOTAL
        pages = sum(math.ceil(c / PAGE_LIMIT) for c in counts)
        key = (not covers, -sum(counts) if not covers else 0, not under_cap,
               is_location_facet(param), pages)
        if best_key is None or key < best_key:
            best, best_key = (param, values), key
    return best


def _norm(text: Any) -> str:
    return " ".join(str(text or "").split()).casefold()


def resolve_facets(wanted: Any, facets: Iterable[dict] | None, name: str = "") -> dict[str, list[str]]:
    """Company `facets: {param: [descriptor, ...]}` -> appliedFacets ids.

    Descriptors are matched case-insensitively against the first page's facet
    values (searched recursively). A missing facet or descriptor raises
    ValueError, so a typo never silently widens or empties the query.
    """
    if not wanted:
        return {}
    if not isinstance(wanted, dict):
        raise ValueError(f"{name}: 'facets' must map a facet name to descriptors")
    flat: dict[str, list[dict]] = {}
    for param, leaves in _flatten(facets):
        flat.setdefault(param, []).extend(leaves)
    out: dict[str, list[str]] = {}
    for param, descriptors in wanted.items():
        if isinstance(descriptors, str):
            descriptors = [descriptors]
        if param not in flat:
            raise ValueError(f"{name}: facet {param!r} not offered by the site "
                             f"(facets: {sorted(flat)})")
        ids: list[str] = []
        for desc in descriptors or []:
            found = [str(v["id"]) for v in flat[param]
                     if v.get("id") and _norm(v.get("descriptor")) == _norm(desc)]
            if not found:
                have = [v.get("descriptor") for v in flat[param]][:10]
                raise ValueError(f"{name}: {param} value {desc!r} not found (values include {have})")
            ids.extend(i for i in found if i not in ids)
        if not ids:
            raise ValueError(f"{name}: facet {param!r} has no descriptors")
        out[str(param)] = ids
    return out


# ---------------------------------------------------------------- listing

class _Site:
    """One Workday site of one company: list/page/split logic."""

    def __init__(self, http: HttpClient, host: str, tenant: str, site: str, name: str):
        self.http, self.host, self.tenant, self.site, self.name = http, host, tenant, site, name
        self.requests = 0

    def page(self, applied: dict, offset: int) -> dict:
        body = {"appliedFacets": applied, "limit": PAGE_LIMIT, "offset": offset, "searchText": ""}
        self.requests += 1
        data = self.http.post_json(list_url(self.host, self.tenant, self.site),
                                   json=body, headers=LIST_HEADERS)
        if not isinstance(data, dict):
            raise ValueError(f"unexpected Workday response type {type(data).__name__}")
        if offset == 0 and "jobPostings" not in data:
            # Not a job list (wrong site, error page): fail rather than
            # report zero jobs, which would close every posting.
            raise ValueError(f"site {self.site!r}: response has no jobPostings "
                             f"(keys: {sorted(data)[:5]})")
        return data

    def collect(self, applied: dict, first: dict | None = None, depth: int = 0,
                min_expected: int = 0) -> list[dict]:
        """All postings for one query. Splits by another facet if paging
        cannot reach them all; raises WorkdayIncomplete if that still leaves
        more than a page missing."""
        if first is None:
            first = self.page(applied, 0)
        total = int(first.get("total") or 0)
        capped = total == CAPPED_TOTAL
        expected = estimate_total(first, applied.keys()) if capped else total
        # Lower bound from outside, e.g. the US value's count on the unfiltered page.
        expected = max(expected, min_expected)
        postings, complete = self._page_through(applied, first, total)
        if complete and not capped:
            return postings
        if total <= 0:
            # No usable total and paging hit the page ceiling: size unknown.
            raise WorkdayIncomplete(f"{self.name}/{self.site}: no total reported and paging "
                                    f"stopped at {len(postings)} postings")
        if not capped and expected - len(postings) <= PAGE_LIMIT:
            # A page or less missing: postings closed while paging, not a limit.
            log.info("%s/%s: paging ended at %d of %d postings",
                     self.name, self.site, len(postings), total)
            return postings
        reason = (f"total capped at {CAPPED_TOTAL} (about {expected} postings)" if capped
                  else f"paging stopped at {len(postings)} of {total} postings")
        where = f"{self.name}/{self.site} {applied or ''}".rstrip()
        if depth >= MAX_SPLIT_DEPTH:
            raise WorkdayIncomplete(f"{where}: {reason}; split depth {depth} reached")
        split = choose_split_facet(first.get("facets"), applied.keys(), expected)
        if split is None:
            raise WorkdayIncomplete(f"{where}: {reason}; no facet to split by")
        param, values = split
        log.info("%s/%s: %s; splitting by %s into %d parts",
                 self.name, self.site, reason, param, len(values))
        merged = {p.get("externalPath"): p for p in postings}
        for v in values:
            sub = self.collect({**applied, param: [v["id"]]}, depth=depth + 1)
            for p in sub:
                merged.setdefault(p.get("externalPath"), p)
        if expected - len(merged) > PAGE_LIMIT:
            raise WorkdayIncomplete(f"{where}: {reason}; split by {param} reached only "
                                    f"{len(merged)} postings")
        log.info("%s/%s: split by %s gave %d unique postings (expected about %d)",
                 self.name, self.site, param, len(merged), expected)
        return list(merged.values())

    def _page_through(self, applied: dict, first: dict, total: int) -> tuple[list[dict], bool]:
        """Page until offset >= total or an empty page. Returns (postings,
        complete). A page with nothing new (Workday wrapping around) also
        stops paging."""
        seen: dict[str, dict] = {}
        limit_total = total if total > 0 else CAPPED_TOTAL
        data, offset, pages = first, 0, 1
        while True:
            posts = [p for p in data.get("jobPostings") or [] if isinstance(p, dict)]
            if not posts:
                return list(seen.values()), offset >= total
            new = 0
            for p in posts:
                key = p.get("externalPath") or requisition_id(p)
                if key not in seen:
                    seen[key] = p
                    new += 1
            if new == 0 and offset > 0:
                log.warning("%s/%s: page at offset %d repeated earlier postings; stopping",
                            self.name, self.site, offset)
                return list(seen.values()), offset >= total
            offset += PAGE_LIMIT
            if offset >= limit_total:
                return list(seen.values()), total > 0 or len(posts) < PAGE_LIMIT
            if pages >= MAX_PAGES:
                log.warning("%s/%s: stopped after %d pages", self.name, self.site, pages)
                return list(seen.values()), False
            data = self.page(applied, offset)
            pages += 1


def _to_job(company: dict, host: str, site: str, posting: dict, today: date,
            us_facet: bool) -> Job:
    path = posting.get("externalPath") or ""
    loc = (posting.get("locationsText") or "").strip()
    label = (posting.get("postedOn") or "").strip()
    return Job(
        company=company["name"],
        category=company.get("category", ""),
        source_id=requisition_id(posting),
        title=(posting.get("title") or "").strip(),
        url=job_url(host, site, path),
        locations=[loc] if loc else [],
        country=US_COUNTRY if us_facet else None,
        us_structured=True if us_facet else None,
        posted=parse_posted(label, today),
        posted_label=label,
        employment_type=posting.get("timeType") or None,
        extra={"externalPath": path, "site": site},
    )


def _add(jobs: dict[str, Job], job: Job) -> None:
    """Dedupe by requisition id; a second posting of the same requisition
    (another site or location) only adds its locations."""
    prev = jobs.get(job.source_id)
    if prev is None:
        jobs[job.source_id] = job
        return
    for loc in job.locations:
        if loc not in prev.locations:
            prev.locations.append(loc)
    if job.us_structured and not prev.us_structured:
        prev.country, prev.us_structured = job.country, job.us_structured


def _info(company: dict, host: str) -> dict[str, Any]:
    return {"site": company.get("site"), "host": host}


# ---------------------------------------------------------------- contract

def _query(company: dict, first: dict) -> tuple[dict, tuple[str, str, int] | None]:
    """appliedFacets for one site: the US facet (if the site has one) plus
    the company's configured `facets`, resolved from the unfiltered first
    page. Returns (appliedFacets, US facet or None)."""
    facets = first.get("facets")
    us = find_us_facet(facets)
    applied: dict[str, list[str]] = {us[0]: [us[1]]} if us else {}
    if "facets" in company and not company["facets"]:
        # e.g. mis-indented YAML: never silently fetch the whole shared site
        raise ValueError(f"{company.get('name')}: 'facets' is present but empty")
    extra = resolve_facets(company.get("facets"), facets, company.get("name", ""))
    if us and us[0] in extra:
        us = None                      # the configured filter replaces the US one
    applied.update(extra)
    return applied, us


def fetch(company: dict, http: HttpClient, today: date | None = None) -> FetchResult:
    """Every posting of the company, US-only when a US facet exists.

    Raises (HttpError, ValueError, WorkdayIncomplete) rather than return a
    partial list, so the pipeline never closes postings it could not see.
    """
    today = today or date.today()
    host, tenant = _host_tenant(company)
    name = company.get("name", tenant)
    jobs: dict[str, Job] = {}
    total = 0
    us_total: int | None = 0
    for site in sites_of(company):
        ws = _Site(http, host, tenant, site, name)
        first = ws.page({}, 0)
        site_total = reported_total(first)
        total += site_total
        applied, us = _query(company, first)
        if applied:
            q_first = ws.page(applied, 0)
            only_us = us is not None and len(applied) == 1
            postings = ws.collect(applied, q_first, min_expected=us[2] if only_us else 0)
            site_us = reported_total(q_first, applied.keys()) if us else None
        else:
            postings = ws.collect({}, first)
            site_us = None
        if site_us is None:
            us_total = None
        elif us_total is not None:
            us_total += site_us
        before = len(jobs)
        for p in postings:
            _add(jobs, _to_job(company, host, site, p, today, us_facet=bool(us)))
        log.info("%s/%s: total %d, facets %s, US total %s, fetched %d postings "
                 "(%d new after dedupe), %d requests",
                 name, site, site_total, sorted(applied) or "none",
                 site_us if site_us is not None else "-", len(postings),
                 len(jobs) - before, ws.requests)
    return FetchResult(jobs=list(jobs.values()), total=total, us_total=us_total,
                       info=_info(company, host))


def validate(company: dict, http: HttpClient, today: date | None = None) -> FetchResult:
    """First page per site: total, and the US total when a US facet exists
    (both estimated past Workday's 2000 cap). Configured facets are resolved
    too, so a wrong descriptor fails here."""
    today = today or date.today()
    host, tenant = _host_tenant(company)
    jobs: dict[str, Job] = {}
    total = 0
    us_total: int | None = 0
    for site in sites_of(company):
        ws = _Site(http, host, tenant, site, company.get("name", tenant))
        first = ws.page({}, 0)
        total += reported_total(first)
        applied, us = _query(company, first)
        page = ws.page(applied, 0) if applied else first
        if us is None:
            us_total = None
        elif us_total is not None:
            us_total += reported_total(page, applied.keys())
        for p in page.get("jobPostings") or []:
            _add(jobs, _to_job(company, host, site, p, today, us_facet=bool(us)))
    return FetchResult(jobs=list(jobs.values()), total=total, us_total=us_total,
                       info=_info(company, host))


def fetch_details(company: dict, job: Job, http: HttpClient) -> dict:
    """Exact posted date, time type, req id and all locations of one job."""
    host, tenant = _host_tenant(company)
    site = job.extra.get("site") or sites_of(company)[0]
    path = job.extra.get("externalPath") or ""
    if not path:
        raise ValueError(f"{job.key}: no externalPath for details")
    data = http.get_json(detail_url(host, tenant, site, path), headers=DETAIL_HEADERS)
    info = (data or {}).get("jobPostingInfo") or {}
    country = info.get("country")
    if isinstance(country, dict):
        country = country.get("descriptor")
    extra_locs = info.get("additionalLocations") or []
    return {
        "startDate": info.get("startDate"),
        "timeType": info.get("timeType"),
        "jobReqId": info.get("jobReqId"),
        "location": info.get("location"),
        "additionalLocations": [str(x) for x in extra_locs if x],
        "country": country,
    }


def apply_details(job: Job, details: dict) -> None:
    """posted <- startDate; employment_type <- timeType; locations <- the
    detail's location + additionalLocations (when present)."""
    if not details:
        return
    start = details.get("startDate")
    if start:
        try:
            job.posted = date.fromisoformat(str(start)[:10])
        except ValueError:
            log.debug("%s: bad startDate %r", job.key, start)
    if details.get("timeType"):
        job.employment_type = details["timeType"]
    locs = []
    for loc in [details.get("location"), *(details.get("additionalLocations") or [])]:
        loc = (loc or "").strip() if isinstance(loc, str) else ""
        if loc and loc not in locs:
            locs.append(loc)
    if locs:
        job.locations = locs
