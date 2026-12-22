"""Workday adapter and CLI --validate tests. Offline: a fake HttpClient
serves fixtures saved (trimmed) from real Workday responses."""
from __future__ import annotations

import copy
import io
import json
from datetime import date
from pathlib import Path

import pytest

import scraper.__main__ as cli
from scraper.models import FetchResult, Job
from scraper.sources import workday

FIX = Path(__file__).parent / "fixtures"
TODAY = date(2026, 12, 22)
KLA = {"name": "KLA", "category": "equipment_eda", "platform": "workday",
       "host": "kla.wd1.myworkdayjobs.com", "tenant": "kla", "site": "Search"}


def load(name: str) -> dict:
    return json.loads((FIX / f"workday_{name}.json").read_text(encoding="utf-8"))


def posting(i: int, path_prefix: str = "/job/City-ST/Engineer", loc: str = "Austin, TX",
            label: str = "Posted Today", req: str | None = None) -> dict:
    rid = req or f"R{i:05d}"
    return {"title": f"Engineer {i}", "externalPath": f"{path_prefix}_{rid}",
            "locationsText": loc, "postedOn": label, "bulletFields": [rid]}


class FakeHttp:
    """Stands in for HttpClient. `handler(url, body)` returns the JSON for a
    list POST; `details` maps detail URLs to JSON for GET."""

    def __init__(self, handler=None, details=None):
        self.handler = handler
        self.details = details or {}
        self.posts: list[tuple[str, dict, dict]] = []
        self.gets: list[str] = []

    def post_json(self, url, json=None, headers=None, **kw):
        self.posts.append((url, copy.deepcopy(json), headers))
        return copy.deepcopy(self.handler(url, json))

    def get_json(self, url, headers=None, **kw):
        self.gets.append(url)
        return copy.deepcopy(self.details[url])


def paged(pool: list[dict], total: int | None = None, facets=None, later_total: int = 0):
    """Serve `pool` 20 at a time like Workday: total and facets on the first
    page only (later pages say total 0, as the real tenants do)."""
    def page(offset: int) -> dict:
        first = offset == 0
        return {"total": (len(pool) if total is None else total) if first else later_total,
                "jobPostings": pool[offset:offset + 20],
                "facets": (facets or []) if first else []}
    return page


# ------------------------------------------------------------ label -> date

@pytest.mark.parametrize("label, expected", [
    ("Posted Today", date(2026, 12, 22)),
    ("Posted Yesterday", date(2026, 12, 21)),
    ("Posted 3 Days Ago", date(2026, 12, 19)),
    ("Posted 1 Day Ago", date(2026, 12, 21)),
    ("posted 29 days ago", date(2026, 11, 23)),
    ("Posted 30+ Days Ago", None),
    ("", None),
    (None, None),
    ("Reposted sometime", None),
])
def test_parse_posted(label, expected):
    assert workday.parse_posted(label, TODAY) == expected


# ------------------------------------------------------------ facet search

def test_us_facet_nested_in_location_main_group():
    # Wolfspeed: locationMainGroup -> [locations, locationCountry]
    found = workday.find_us_facet(load("list_nested")["facets"])
    assert found == ("locationCountry", "bc33aa3152ec42d4995f4791a106ed09", 160)


def test_us_facet_flat():
    # KLA Search: top-level "Country" facet
    param, value_id, count = workday.find_us_facet(load("list_flat")["facets"])
    assert (param, count) == ("Country", 528)
    assert value_id == "bc33aa3152ec42d4995f4791a106ed09"


def test_no_country_facet():
    # Micron: only the per-site locations facet
    assert workday.find_us_facet(load("list_no_country")["facets"]) is None


def test_us_facet_ignores_locations_and_prefers_largest_count():
    facets = [
        {"facetParameter": "locationMainGroup", "values": [
            {"facetParameter": "locations", "descriptor": "Locations", "values": [
                {"descriptor": "United States", "id": "remote-us", "count": 3}]},
            {"facetParameter": "locationHierarchy1", "descriptor": "Locations", "values": [
                {"descriptor": "United States", "id": "us-h1", "count": 40},
                {"descriptor": "India", "id": "in", "count": 9}]},
        ]},
        {"facetParameter": "Country", "values": [
            {"descriptor": "United States of America", "id": "us-c", "count": 41}]},
    ]
    assert workday.find_us_facet(facets) == ("Country", "us-c", 41)
    only_locations = [facets[0]["values"][0]]
    assert workday.find_us_facet(only_locations) is None


# ------------------------------------------------------------ ids and URLs

def test_requisition_id_skips_label_bullets():
    nested = load("list_nested")["jobPostings"]
    assert workday.requisition_id(nested[0]) == "26-1210"   # ['Fixed Term Employee (Fixed Term)', '26-1210']
    assert workday.requisition_id(nested[1]) == "26-1129"   # ['Regular', '26-1129']
    intel = load("intel_postings")["jobPostings"]
    assert workday.requisition_id(intel[0]) == "JR0284843"  # ['Spotlight Job', 'JR0284843']
    assert workday.requisition_id(load("list_flat")["jobPostings"][0]) == "2641304"


def test_requisition_id_falls_back_to_external_path():
    p = {"externalPath": "/job/X/Engineer_123", "bulletFields": ["Regular"]}
    assert workday.requisition_id(p) == "/job/X/Engineer_123"
    assert workday.requisition_id({"externalPath": "/job/Y/Z"}) == "/job/Y/Z"


def test_urls():
    assert workday.list_url("kla.wd1.myworkdayjobs.com", "kla", "Search") == \
        "https://kla.wd1.myworkdayjobs.com/wday/cxs/kla/Search/jobs"
    assert workday.job_url("kla.wd1.myworkdayjobs.com", "UR", "/job/A/B_1") == \
        "https://kla.wd1.myworkdayjobs.com/en-US/UR/job/A/B_1"
    assert workday.detail_url("nxp.myworkdayjobs.com", "nxp", "careers", "/job/A/B_1") == \
        "https://nxp.myworkdayjobs.com/wday/cxs/nxp/careers/job/A/B_1"


def test_sites_of():
    assert workday.sites_of({"site": "External"}) == ["External"]
    assert workday.sites_of({"site": ["Search", "UR"]}) == ["Search", "UR"]
    with pytest.raises(ValueError):
        workday.sites_of({"name": "X"})


# ------------------------------------------------------------ fetch: US facet + paging

def test_fetch_applies_us_facet_and_pages_to_total():
    first = load("list_flat")                       # unfiltered first page, total 1242
    us_pool = [posting(i) for i in range(45)]
    later = load("list_page")                       # real later page: total 0, no facets
    assert later["total"] == 0
    us_page = paged(us_pool, later_total=later["total"])

    def handler(url, body):
        assert url == "https://kla.wd1.myworkdayjobs.com/wday/cxs/kla/Search/jobs"
        assert body["limit"] == 20 and body["searchText"] == ""
        if not body["appliedFacets"]:
            return first
        assert body["appliedFacets"] == {"Country": ["bc33aa3152ec42d4995f4791a106ed09"]}
        return us_page(body["offset"])

    http = FakeHttp(handler)
    res = workday.fetch(KLA, http, today=TODAY)

    offsets = [(bool(b["appliedFacets"]), b["offset"]) for _, b, _ in http.posts]
    assert offsets == [(False, 0), (True, 0), (True, 20), (True, 40)]   # stops: 60 >= 45
    assert http.posts[0][2]["Content-Type"] == "application/json"
    assert http.posts[0][2]["Accept-Language"] == "en-US"
    assert isinstance(res, FetchResult)
    assert (res.total, res.us_total, len(res.jobs)) == (1242, 45, 45)
    assert res.info == {"site": "Search", "host": "kla.wd1.myworkdayjobs.com"}
    j = res.jobs[0]
    assert j.us_structured is True and j.country == "United States"
    assert j.source_id == "R00000" and j.company == "KLA" and j.category == "equipment_eda"
    assert j.url == "https://kla.wd1.myworkdayjobs.com/en-US/Search/job/City-ST/Engineer_R00000"
    assert j.posted == TODAY and j.posted_label == "Posted Today"
    assert j.locations == ["Austin, TX"]
    assert j.extra == {"externalPath": "/job/City-ST/Engineer_R00000", "site": "Search"}


def test_fetch_without_country_facet_pages_everything():
    first_fixture = load("list_no_country")
    pool = [posting(i, loc="Fab 10A, Singapore" if i % 2 else "Boise, ID - Main Site",
                    label="Posted 30+ Days Ago") for i in range(25)]
    page = paged(pool, facets=first_fixture["facets"])
    http = FakeHttp(lambda url, body: page(body["offset"]))
    company = {**KLA, "name": "Micron", "host": "micron.wd1.myworkdayjobs.com",
               "tenant": "micron", "site": "External", "category": "chipmakers"}
    res = workday.fetch(company, http, today=TODAY)
    assert all(not b["appliedFacets"] for _, b, _ in http.posts)
    assert [b["offset"] for _, b, _ in http.posts] == [0, 20]
    assert (res.total, res.us_total, len(res.jobs)) == (25, None, 25)
    j = res.jobs[1]
    assert j.us_structured is None and j.country is None
    assert j.locations == ["Fab 10A, Singapore"]          # left for classify.py
    assert j.posted is None and j.posted_label == "Posted 30+ Days Ago"


def test_paging_stops_on_empty_page():
    pool = [posting(i) for i in range(40)]
    page = paged(pool, total=50)                           # says 50, serves 40
    http = FakeHttp(lambda url, body: page(body["offset"]))
    res = workday.fetch(KLA, http, today=TODAY)
    assert [b["offset"] for _, b, _ in http.posts] == [0, 20, 40]
    assert len(res.jobs) == 40 and res.total == 50


def test_paging_stops_when_a_page_repeats_and_fails_if_short():
    pool = [posting(i) for i in range(20)]

    def handler(url, body):                                # wraps to page one
        return {"total": 100 if body["offset"] == 0 else 0, "jobPostings": pool, "facets": []}

    http = FakeHttp(handler)
    # 80 postings unreachable and no facet to split by: fail the company
    # (pipeline then leaves its jobs untouched) instead of returning 20.
    with pytest.raises(workday.WorkdayIncomplete, match="no facet to split by"):
        workday.fetch(KLA, http, today=TODAY)
    assert len(http.posts) == 2                            # stopped at the repeat


def test_capped_total_splits_by_another_facet(monkeypatch):
    monkeypatch.setattr(workday, "CAPPED_TOTAL", 40)
    fam_a = [posting(i, path_prefix="/job/A/Eng") for i in range(30)]
    fam_b = [posting(i, path_prefix="/job/B/Eng") for i in range(30, 55)]
    everything = fam_a + fam_b
    facets = [
        {"facetParameter": "timeType", "values": [{"descriptor": "Full time", "id": "ft", "count": 55}]},
        {"facetParameter": "jobFamilyGroup", "values": [
            {"descriptor": "Engineering", "id": "fa", "count": 30},
            {"descriptor": "Operations", "id": "fb", "count": 25}]},
        {"facetParameter": "distance", "values": [
            {"descriptor": "10 mi", "id": "d1", "count": 5}, {"descriptor": "20 mi", "id": "d2", "count": 9}]},
    ]

    def handler(url, body):
        fam = body["appliedFacets"].get("jobFamilyGroup")
        if fam is None:                                    # capped: total 40, wraps after 40
            off = body["offset"] % 40
            return {"total": 40 if body["offset"] == 0 else 0,
                    "jobPostings": everything[off:off + 20], "facets": facets}
        pool = fam_a if fam == ["fa"] else fam_b
        return paged(pool, facets=[])(body["offset"])

    http = FakeHttp(handler)
    res = workday.fetch(KLA, http, today=TODAY)
    assert len(res.jobs) == 55 and len({j.source_id for j in res.jobs}) == 55
    assert res.total == 55                                 # estimated, not the capped 40
    split_calls = [b["appliedFacets"] for _, b, _ in http.posts if b["appliedFacets"]]
    assert {"jobFamilyGroup": ["fa"]} in split_calls and {"jobFamilyGroup": ["fb"]} in split_calls
    assert not any("distance" in a for a in split_calls)
    assert all(b["offset"] < 40 for _, b, _ in http.posts)


def _capped_tenant(pool, facets, cap=40):
    """Fake tenant serving `pool` (postings with _fam/_rt tags) like Workday:
    filters by appliedFacets, reports `cap` as total and wraps past it."""
    def handler(url, body):
        applied, off = body["appliedFacets"], body["offset"]
        sel = pool
        if "jobFamilyGroup" in applied:
            sel = [p for p in sel if p["_fam"] in applied["jobFamilyGroup"]]
        if "remoteType" in applied:
            sel = [p for p in sel if p["_rt"] in applied["remoteType"]]
        capped = len(sel) >= cap
        if capped:
            off %= cap
        return {"total": (cap if capped else len(sel)) if body["offset"] == 0 else 0,
                "jobPostings": sel[off:off + 20], "facets": facets}
    return handler


def _probe_pool(n=55):
    # n postings: every one has a job family; only 42 have a remoteType.
    pool = []
    for i in range(n):
        p = posting(i)
        p["_fam"] = "fa" if i < 30 else "fb"
        p["_rt"] = ("hy" if i < 20 else "on") if i < 42 else None
        pool.append(p)
    return pool


FAM = {"facetParameter": "jobFamilyGroup", "values": [
    {"descriptor": "Eng", "id": "fa", "count": 30}, {"descriptor": "Ops", "id": "fb", "count": 25}]}
REMOTE = {"facetParameter": "remoteType", "values": [
    {"descriptor": "Hybrid", "id": "hy", "count": 20}, {"descriptor": "Onsite", "id": "on", "count": 22}]}


def test_capped_split_ignores_partial_facet(monkeypatch):
    # Reviewer's probe: remoteType "covers" the capped 40 but not the real 55.
    monkeypatch.setattr(workday, "CAPPED_TOTAL", 40)
    http = FakeHttp(_capped_tenant(_probe_pool(), [FAM, REMOTE]))
    assert workday.choose_split_facet([FAM, REMOTE], set(), 55)[0] == "jobFamilyGroup"
    res = workday.fetch(KLA, http, today=TODAY)
    assert len(res.jobs) == 55 and res.total == 55
    assert not any("remoteType" in b["appliedFacets"] for _, b, _ in http.posts)


def test_capped_split_that_stays_short_raises(monkeypatch):
    # Only a partial facet can split: it reaches 42 of 80 postings -> fail.
    monkeypatch.setattr(workday, "CAPPED_TOTAL", 40)
    fam_counts_only = {"facetParameter": "jobFamilyGroup", "values": [
        {"descriptor": "All", "id": "all", "count": 80}]}  # one value: not splittable
    http = FakeHttp(_capped_tenant(_probe_pool(80), [fam_counts_only, REMOTE]))
    with pytest.raises(workday.WorkdayIncomplete, match="reached only 42"):
        workday.fetch(KLA, http, today=TODAY)


def test_capped_without_split_facet_raises(monkeypatch):
    monkeypatch.setattr(workday, "CAPPED_TOTAL", 40)
    http = FakeHttp(_capped_tenant(_probe_pool(), []))
    with pytest.raises(workday.WorkdayIncomplete, match="capped"):
        workday.fetch(KLA, http, today=TODAY)


def test_estimate_and_reported_total():
    flat = load("list_flat")                               # uncapped KLA: facets agree
    assert workday.estimate_total(flat) == 1242 == workday.reported_total(flat)
    capped = {"total": 2000, "facets": [
        {"facetParameter": "jobFamilyGroup", "values": [{"id": "a", "count": 1600},
                                                        {"id": "b", "count": 1076}]},
        {"facetParameter": "locationMainGroup", "values": [
            {"facetParameter": "locations", "values": [{"id": "x", "count": 4474}]}]},
        {"facetParameter": "Country", "values": [{"id": "us", "count": 3000}]},
    ]}
    assert workday.estimate_total(capped) == 2676          # location facets ignored
    assert workday.reported_total(capped) == 2676
    assert workday.estimate_total(capped, exclude={"jobFamilyGroup"}) == 2000
    assert workday.reported_total({"total": 1999, "facets": capped["facets"]}) == 1999


def test_choose_split_facet_prefers_covering_facet_under_cap():
    def facet(param, *counts):
        return {"facetParameter": param,
                "values": [{"descriptor": f"{param}{i}", "id": f"{param}{i}", "count": c}
                           for i, c in enumerate(counts)]}
    facets = [
        facet("partial", 900, 900),           # does not cover 2500
        facet("big", 2100, 400),              # covers, but one value over the cap
        facet("family", 1500, 1000),          # covers, every value under the cap
        facet("sites", 100, 100, 1000, 900, 900, 600),  # covers, more pages
        facet("Country", 1300, 1200),         # already applied
    ]
    param, values = workday.choose_split_facet(facets, exclude={"Country"}, expected=2500)
    assert param == "family" and len(values) == 2
    assert workday.choose_split_facet(facets[:2], exclude=set(), expected=2500)[0] == "big"
    assert workday.choose_split_facet([], exclude=set(), expected=10) is None
    # neither covers: the larger coverage wins, even if it needs more pages
    two_partial = [facet("small", 300, 300), facet("wider", 50, 50, 50, 50, 50, 50, 500, 500)]
    assert workday.choose_split_facet(two_partial, set(), 2500)[0] == "wider"
    # both cover: a non-location facet beats a location facet with fewer pages
    loc_vs_family = [facet("locationCountry", 1900, 700),                # 130 pages
                     facet("jobFamilyGroup", 900, 900, 790, 10)]         # 131 pages
    assert workday.choose_split_facet(loc_vs_family, set(), 2600)[0] == "jobFamilyGroup"
    # real KLA facets (trimmed fixture): picks a facet that covers all 1242
    param, values = workday.choose_split_facet(load("list_flat")["facets"], {"Country"}, 1242)
    assert sum(int(v["count"]) for v in values) >= 1242


# ------------------------------------------------------------ several sites

def test_two_sites_deduped_by_requisition_id():
    search_first = {"total": 3, "facets": load("list_flat")["facets"], "jobPostings": []}
    search_us = [posting(1, path_prefix="/job/Milpitas-CA/Eng", loc="Milpitas, CA"),
                 posting(2, path_prefix="/job/Ann-Arbor-MI/Eng", loc="Ann Arbor, MI")]
    ur_pool = [posting(2, path_prefix="/job/Chandler-AZ/Eng-Intern", loc="Chandler, AZ"),
               posting(3, path_prefix="/job/Chandler-AZ/Eng-Intern", loc="Chandler, AZ")]

    def handler(url, body):
        if "/Search/" in url:
            if not body["appliedFacets"]:
                return search_first
            return paged(search_us)(body["offset"])
        assert "/UR/" in url
        return paged(ur_pool, facets=load("list_no_country")["facets"])(body["offset"])

    http = FakeHttp(handler)
    res = workday.fetch({**KLA, "site": ["Search", "UR"]}, http, today=TODAY)
    by_id = {j.source_id: j for j in res.jobs}
    assert sorted(by_id) == ["R00001", "R00002", "R00003"]
    assert by_id["R00002"].url.startswith("https://kla.wd1.myworkdayjobs.com/en-US/Search/")
    assert by_id["R00002"].locations == ["Ann Arbor, MI", "Chandler, AZ"]
    assert by_id["R00002"].us_structured is True
    assert by_id["R00003"].url.startswith("https://kla.wd1.myworkdayjobs.com/en-US/UR/")
    assert by_id["R00003"].us_structured is None
    assert res.total == 3 + 2
    assert res.us_total is None                            # UR has no country facet
    assert res.info["site"] == ["Search", "UR"]


# ------------------------------------------------------------ validate

def test_validate_first_page_only():
    first = load("list_flat")

    def handler(url, body):
        if not body["appliedFacets"]:
            return first
        return {"total": 528, "jobPostings": load("list_page")["jobPostings"], "facets": []}

    http = FakeHttp(handler)
    res = workday.validate(KLA, http)
    assert len(http.posts) == 2
    assert (res.total, res.us_total) == (1242, 528)
    assert res.jobs and all(j.us_structured for j in res.jobs)


def test_validate_rejects_non_workday_json():
    http = FakeHttp(lambda url, body: {"error": "not found"})
    with pytest.raises(ValueError):
        workday.validate(KLA, http)
    with pytest.raises(ValueError):                       # fetch too: never "0 jobs"
        workday.fetch(KLA, http)


def test_validate_reports_estimated_total_when_capped():
    nvidia_like = {"total": 2000, "jobPostings": [posting(1)], "facets": [
        {"facetParameter": "jobFamilyGroup", "values": [{"descriptor": "Eng", "id": "e", "count": 1600},
                                                        {"descriptor": "Ops", "id": "o", "count": 1076}]},
        {"facetParameter": "locationHierarchy1", "values": [
            {"descriptor": "United States", "id": "us", "count": 1508}]}]}
    us_page = {"total": 1508, "jobPostings": [posting(1)], "facets": []}
    http = FakeHttp(lambda url, body: us_page if body["appliedFacets"] else nvidia_like)
    res = workday.validate(KLA, http)
    assert (res.total, res.us_total) == (2676, 1508)


# ------------------------------------------------------------ configured facets

SAMSUNG = {"name": "Samsung Austin Semiconductor", "category": "chipmakers", "platform": "workday",
           "host": "sec.wd3.myworkdayjobs.com", "tenant": "sec", "site": "Samsung_Careers",
           "facets": {"hiringCompany": ["samsung austin  semiconductor, llc."]}}
SAS_ID = "189767dd6c9201aedeefa811a729d283"
US_ID = "bc33aa3152ec42d4995f4791a106ed09"


def test_resolve_facets_by_descriptor():
    facets = load("list_samsung")["facets"]
    assert workday.resolve_facets(SAMSUNG["facets"], facets, "S") == {"hiringCompany": [SAS_ID]}
    assert workday.resolve_facets(None, facets) == {}
    # nested facets resolve too (Wolfspeed: locationMainGroup -> locationCountry)
    nested = load("list_nested")["facets"]
    assert workday.resolve_facets({"locationCountry": "Germany"}, nested) == \
        {"locationCountry": [v["id"] for p, l in workday._flatten(nested) if p == "locationCountry"
                             for v in l if v["descriptor"] == "Germany"]}
    with pytest.raises(ValueError, match="not found"):
        workday.resolve_facets({"hiringCompany": ["Samsung Semiconductor, Inc."]}, facets, "S")
    with pytest.raises(ValueError, match="not offered"):
        workday.resolve_facets({"businessUnit": ["DS"]}, facets, "S")
    with pytest.raises(ValueError):
        workday.resolve_facets(["hiringCompany"], facets, "S")


def test_fetch_combines_configured_facet_with_us_facet():
    first = load("list_samsung")
    filtered = [posting(i, loc="Taylor, TX") for i in range(25)]

    def handler(url, body):
        if not body["appliedFacets"]:
            return first
        assert body["appliedFacets"] == {"Location_Country": [US_ID], "hiringCompany": [SAS_ID]}
        return paged(filtered)(body["offset"])

    http = FakeHttp(handler)
    res = workday.fetch(SAMSUNG, http, today=TODAY)
    assert (res.total, res.us_total, len(res.jobs)) == (607, 25, 25)
    assert all(j.us_structured for j in res.jobs)
    res = workday.validate(SAMSUNG, http)
    assert (res.total, res.us_total) == (607, 25)


def test_missing_descriptor_fails_before_fetching_everything():
    http = FakeHttp(lambda url, body: load("list_samsung"))
    company = {**SAMSUNG, "facets": {"hiringCompany": ["Samsung Semiconductor, Inc."]}}
    with pytest.raises(ValueError, match="not found"):
        workday.fetch(company, http)
    assert len(http.posts) == 1                            # only the first page
    with pytest.raises(ValueError, match="not found"):
        workday.validate(company, http)


# ------------------------------------------------------------ details

def test_fetch_and_apply_details():
    detail = load("detail")
    nvidia = {"name": "NVIDIA", "category": "chipmakers", "platform": "workday",
              "host": "nvidia.wd5.myworkdayjobs.com", "tenant": "nvidia",
              "site": "NVIDIAExternalCareerSite"}
    path = "/job/India-Pune/Senior-System-Software-Engineer_JR2032146"
    url = "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite" + path
    http = FakeHttp(details={url: detail})
    job = Job(company="NVIDIA", category="chipmakers", source_id="JR2032146",
              title="Senior System Software Engineer", url="u", locations=["2 Locations"],
              posted=None, posted_label="Posted Today",
              extra={"externalPath": path, "site": "NVIDIAExternalCareerSite"})
    details = workday.fetch_details(nvidia, job, http)
    assert http.gets == [url]
    assert details["startDate"] == "2026-12-22" and details["jobReqId"] == "JR2032146"
    assert details["country"] == "India"
    json.dumps(details)                                    # cacheable in state
    workday.apply_details(job, details)
    assert job.posted == date(2026, 12, 22)
    assert job.employment_type == "Full time"
    assert job.locations == ["India, Pune", "India, Bengaluru"]


def test_apply_details_tolerates_missing_fields():
    job = Job(company="X", category="c", source_id="1", title="t", url="u",
              locations=["Austin, TX"], posted=date(2026, 12, 1))
    workday.apply_details(job, {"startDate": "not-a-date", "location": None})
    assert job.posted == date(2026, 12, 1) and job.locations == ["Austin, TX"]
    workday.apply_details(job, {})
    assert job.employment_type is None


# ------------------------------------------------------------ CLI

class FakeAdapter:
    def __init__(self, calls, fail=False):
        self.calls, self.fail = calls, fail

    def validate(self, company, http):
        self.calls.append(company["name"])
        if self.fail:
            raise RuntimeError("HTTP 422 for https://x/wday/cxs/x/y/jobs")
        return FetchResult(jobs=[], total=10, us_total=4)


def test_validate_loop_continues_after_failure():
    calls: list[str] = []
    companies = [
        {"name": "Alpha", "platform": "workday"},
        {"name": "Broken", "platform": "workday"},
        {"name": "Manual Co", "platform": "manual", "careers_url": "https://example.com"},
        {"name": "Delta", "platform": "greenhouse"},
    ]
    adapters = {"Broken": FakeAdapter(calls, fail=True)}
    out = io.StringIO()
    rows = cli.run_validate(companies, http=None,
                            adapter_for=lambda p, c: adapters.get(c["name"], FakeAdapter(calls)),
                            out=out)
    assert calls == ["Alpha", "Broken", "Delta"]           # manual skipped, loop continued
    assert [r["ok"] for r in rows] == [True, False, True]
    text = out.getvalue()
    assert "Broken" in text and "FAILED" in text and "HTTP 422" in text
    assert "OK: 2/3 non-manual sources (67%)" in text
    assert "Manual Co" not in text and "1 manual not checked" in text


def test_main_validate_exit_code_zero(monkeypatch, capsys):
    companies = [{"name": "Broken", "platform": "workday"}, {"name": "Fine", "platform": "lever"}]
    monkeypatch.setattr(cli, "load_companies", lambda: companies)
    monkeypatch.setattr(cli, "get_adapter",
                        lambda p, c: FakeAdapter([], fail=c["name"] == "Broken"))
    assert cli.main(["--validate"]) == 0
    out = capsys.readouterr().out
    assert "OK: 1/2" in out
    assert cli.main(["--validate", "--only", "fine"]) == 0
    assert "OK: 1/1" in capsys.readouterr().out
    assert cli.main(["--validate", "--only", "nobody"]) == 2


def test_select_only():
    cs = [{"name": "Micron"}, {"name": "Microchip"}, {"name": "Samsung Austin Semiconductor"},
          {"name": "KLA"}]
    assert cli.select(cs, "micron") == [cs[0]]             # exact wins over substring
    assert cli.select(cs, "samsung") == [cs[2]]
    assert cli.select(cs, "micro") == cs[:2]
    assert cli.select(cs, None) == cs


def test_only_ambiguous_substring_exits_2(monkeypatch, capsys):
    companies = [{"name": "Micron", "platform": "workday"},
                 {"name": "Microchip", "platform": "workday"}]
    monkeypatch.setattr(cli, "load_companies", lambda: companies)
    calls: list[str] = []
    monkeypatch.setattr(cli, "get_adapter", lambda p, c: FakeAdapter(calls))
    assert cli.main(["--validate", "--only", "micro"]) == 2
    err = capsys.readouterr().err
    assert "Micron, Microchip" in err and calls == []
    assert cli.main(["--validate", "--only", "MICRON"]) == 0
    assert calls == ["Micron"]


def test_companies_yaml_is_valid():
    companies = cli.load_companies()
    names = [c["name"] for c in companies]
    assert len(names) == len(set(names))
    for c in companies:
        assert c["category"] in {"chipmakers", "equipment_eda", "packaging_test", "startups"}
        assert c.get("careers_url", "").startswith("https://")
        if c["platform"] == "workday":
            assert c["host"].endswith(".myworkdayjobs.com") and c["tenant"]
            assert workday.sites_of(c)
            for param, descriptors in (c.get("facets") or {}).items():
                assert isinstance(param, str) and descriptors
                assert all(isinstance(d, str) and d for d in descriptors)
    samsung = next(c for c in companies if c["name"].startswith("Samsung"))
    assert samsung["facets"] == {"hiringCompany": ["Samsung Austin Semiconductor, LLC."]}
    workday_names = {c["name"] for c in companies if c["platform"] == "workday"}
    assert {"Micron", "KLA", "NXP", "Intel", "NVIDIA", "Applied Materials", "Cadence"} <= workday_names
    manual = {c["name"] for c in companies if c["platform"] == "manual"}
    assert {"Amkor Technology", "TSMC", "Texas Instruments", "AMD", "Lam Research",
            "Qualcomm", "ASML", "Synopsys"} <= manual


# ------------------------------------------------------------ round-2 safety fixes

def test_no_total_and_page_ceiling_raises(monkeypatch):
    # Reviewer probe0: total 0 on every page, 55 postings, ceiling 40.
    monkeypatch.setattr(workday, "CAPPED_TOTAL", 40)
    pool = [posting(i) for i in range(55)]
    http = FakeHttp(lambda url, body: {"total": 0, "facets": [],
                                       "jobPostings": pool[body["offset"]:body["offset"] + 20]})
    with pytest.raises(workday.WorkdayIncomplete, match="no total"):
        workday.fetch(KLA, http, today=TODAY)


def test_no_total_but_short_list_is_fine():
    pool = [posting(i) for i in range(7)]
    http = FakeHttp(lambda url, body: {"total": 0, "facets": [],
                                       "jobPostings": pool[body["offset"]:body["offset"] + 20]})
    assert len(workday.fetch(KLA, http, today=TODAY).jobs) == 7


@pytest.mark.parametrize("empty", [None, {}, []])
def test_empty_facets_key_raises(empty):
    http = FakeHttp(lambda url, body: load("list_samsung"))
    company = {**SAMSUNG, "facets": empty}
    with pytest.raises(ValueError, match="present but empty"):
        workday.fetch(company, http)
    assert len(http.posts) == 1
    with pytest.raises(ValueError, match="present but empty"):
        workday.validate(company, http)


def test_capped_us_query_uses_us_count_as_lower_bound(monkeypatch):
    # Reviewer probe B: US value count 80 on the unfiltered page; the capped US
    # query's own facets only cover 42 (remoteType), so its estimate says 42.
    monkeypatch.setattr(workday, "CAPPED_TOTAL", 40)
    country = {"facetParameter": "Country", "values": [
        {"descriptor": "United States of America", "id": "us", "count": 80}]}
    http = FakeHttp(_capped_tenant(_probe_pool(80), [country, REMOTE]))
    with pytest.raises(workday.WorkdayIncomplete, match="about 80"):
        workday.fetch(KLA, http, today=TODAY)
