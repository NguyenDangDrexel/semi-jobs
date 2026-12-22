"""Greenhouse, Lever, Ashby, SmartRecruiters and auto adapters (milestone M3).

Offline: every request goes to FakeHttp. Fixtures are trimmed real responses
saved on 2026-12-22 (descriptions removed):
- greenhouse_jobs.json / greenhouse_board.json: SambaNova board; the last job
  had `first_published` removed to test the updated_at fallback.
- lever_postings.json: Palantir board; the last posting got a second
  location ("New York, NY") added to test multi-location handling.
- ashby_board.json: Etched + Cerebras boards; one posting set to
  isListed false and one with its `id` removed, to test those rules.
- smartrecruiters_postings.json: NOT a live response (api.smartrecruiters.com
  robots.txt disallows us); built from the documented "List postings" shape.
"""
from __future__ import annotations

import copy
import json
import logging
import threading
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

import pytest

from scraper.http import HttpError
from scraper.models import FetchResult
from scraper.sources import ashby, auto, get_adapter, greenhouse, lever, smartrecruiters

FIX = Path(__file__).parent / "fixtures"


def fixture(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


class FakeHttp:
    """Stands in for HttpClient. routes: url -> data | status int | Exception."""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls: list[str] = []

    def get_json(self, url, **kw):
        if kw.get("params"):
            url = url + "?" + urlencode(kw["params"])
        self.calls.append(url)
        r = self.routes.get(url, 404)
        if isinstance(r, Exception):
            raise r
        if isinstance(r, int):
            raise HttpError(f"HTTP {r} for {url}", r, url)
        return copy.deepcopy(r)


@pytest.fixture(autouse=True)
def no_lever_pause(monkeypatch):
    monkeypatch.setattr(lever, "_sleep", lambda s: None)


def co(name="Acme", **kw):
    return {"name": name, "category": "startups", **kw}


GH_JOBS = "https://boards-api.greenhouse.io/v1/boards/{}/jobs"
GH_BOARD = "https://boards-api.greenhouse.io/v1/boards/{}"
LV = "https://api.lever.co/v0/postings/{}?mode=json"
AS = "https://api.ashbyhq.com/posting-api/job-board/{}"


# ------------------------------------------------------------------ contract

@pytest.mark.parametrize("platform", ["greenhouse", "lever", "ashby", "smartrecruiters", "auto"])
def test_adapters_follow_contract(platform):
    mod = get_adapter(platform)
    assert callable(mod.fetch) and callable(mod.validate)


# ------------------------------------------------------------------ Greenhouse

def test_greenhouse_parse_fixture():
    jobs = greenhouse.parse(co("SambaNova", slug="sambanovasystems"), fixture("greenhouse_jobs.json"))
    assert [j.source_id for j in jobs] == ["6271183004", "6144556004", "6282590004", "5719056004"]
    intern = jobs[0]
    assert intern.company == "SambaNova" and intern.category == "startups"
    assert intern.title == "AI Performance Engineer Intern"          # trailing space stripped
    assert intern.locations == ["Austin, Texas, United States", "San Jose, California, United States"]
    assert intern.url == "https://sambanova.ai/sambanova-available-positions/?gh_jid=6271183004"
    assert intern.posted == date(2026, 11, 25)                        # first_published
    assert intern.employment_type == "Intern"                         # metadata "Employment Type"
    assert intern.country is None and intern.us_structured is None    # no structured country
    assert jobs[1].locations == ["Tokyo Prefecture, Japan"]
    assert jobs[1].posted == date(2026, 8, 14)                        # first_published, not updated_at
    assert jobs[2].locations == ["Remote - US"]
    no_first_published = jobs[3]
    assert no_first_published.posted is None                          # never updated_at
    assert no_first_published.extra["updated_at"] == "2026-09-30T20:22:11-04:00"
    assert no_first_published.employment_type == "Full-time"
    assert "updated_at" not in jobs[0].extra


def test_greenhouse_fetch_and_board_name():
    http = FakeHttp({GH_JOBS.format("sambanovasystems"): fixture("greenhouse_jobs.json"),
                     GH_BOARD.format("sambanovasystems"): fixture("greenhouse_board.json")})
    company = co("SambaNova", slug="sambanovasystems")
    result = greenhouse.validate(company, http)
    assert isinstance(result, FetchResult)
    assert result.total == 4 and len(result.jobs) == 4 and result.us_total is None
    assert result.info == {"slug": "sambanovasystems"}
    assert http.calls == [GH_JOBS.format("sambanovasystems")]
    assert greenhouse.board_name(company, http) == "SambaNova"


def test_greenhouse_board_name_falls_back_to_company_name():
    http = FakeHttp({GH_BOARD.format("x"): 500})
    assert greenhouse.board_name(co(slug="x"), http, fixture("greenhouse_jobs.json")) == "SambaNova"


def test_greenhouse_missing_board_raises_404():
    with pytest.raises(HttpError) as err:
        greenhouse.fetch(co(slug="nope"), FakeHttp())
    assert err.value.status == 404


# ------------------------------------------------------------------ Lever

def test_lever_parse_fixture():
    jobs = lever.parse(co("Palantir", slug="palantir"), fixture("lever_postings.json"))
    assert len(jobs) == 4
    us, intern, gb, multi = jobs
    assert us.source_id == "ab7e3425-81d5-4705-a7b5-cd60c8a45cdb"
    assert us.title == "Backend Software Engineer - Application Development"
    assert us.url == "https://jobs.lever.co/palantir/ab7e3425-81d5-4705-a7b5-cd60c8a45cdb"
    assert us.locations == ["New York, NY"]
    assert (us.country, us.us_structured) == ("US", True)
    assert us.employment_type == "Full-time"
    assert us.posted == date(2024, 3, 11)                             # createdAt ms, UTC
    assert intern.employment_type == "Internship" and intern.posted == date(2025, 12, 11)
    assert (gb.country, gb.us_structured) == ("GB", False)            # one non-US location
    assert multi.locations == ["London, United Kingdom", "New York, NY"]
    assert (multi.country, multi.us_structured) == (None, None)       # another location may be US
    assert multi.extra["primary_country"] == "GB"
    assert multi.posted == date(2026, 12, 15)


def test_lever_region_and_errors():
    assert lever.postings_url(co(slug="acme")) == LV.format("acme")
    assert lever.postings_url(co(slug="acme", region="eu")) == \
        "https://api.eu.lever.co/v0/postings/acme?mode=json"
    with pytest.raises(ValueError):
        lever.postings_url(co(slug="acme", region="mars"))
    with pytest.raises(ValueError):
        lever.parse(co(slug="acme"), {"ok": False, "error": "Document not found"})
    http = FakeHttp({"https://api.eu.lever.co/v0/postings/acme?mode=json": fixture("lever_postings.json")})
    result = lever.fetch(co(slug="acme", region="eu"), http)
    assert result.total == 4 and result.info == {"slug": "acme", "region": "eu"}


def test_lever_honors_crawl_delay(monkeypatch):
    t = [100.0]
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        t[0] += s

    monkeypatch.setattr(lever, "_clock", lambda: t[0])
    monkeypatch.setattr(lever, "_sleep", sleep)
    monkeypatch.setattr(lever, "_last_request", 0.0)
    http = FakeHttp({LV.format("a"): [], LV.format("b"): []})
    lever.fetch(co(slug="a"), http)
    t[0] += 0.25
    lever.fetch(co(slug="b"), http)
    assert sleeps == [pytest.approx(0.75)]


# ------------------------------------------------------------------ Ashby

def test_ashby_parse_fixture():
    jobs = ashby.parse(co("Etched", slug="etched"), fixture("ashby_board.json"))
    by_title = {j.title: j for j in jobs}
    assert len(jobs) == 6                                             # isListed false skipped
    assert "Manufacturing Operations Program Manager (Taiwan)" not in by_title

    intern = by_title["Mechanical / Thermal Intern"]
    assert intern.source_id == "f05e3218-5ec7-41d1-bc99-bb7014422229"
    assert intern.url == "https://jobs.ashbyhq.com/Etched/f05e3218-5ec7-41d1-bc99-bb7014422229"
    assert intern.employment_type == "Intern"
    assert intern.posted == date(2026, 2, 7)
    assert (intern.country, intern.us_structured) == ("United States", True)
    assert intern.locations == ["San Jose"]

    usa = by_title["Design Verification Engineer - Interface IP"]
    assert (usa.country, usa.us_structured) == ("United States of America", True)

    toronto = by_title["Applied Machine Learning Research Scientist"]
    assert toronto.locations == ["Toronto, CAN", "Sunnyvale, CA"]
    assert (toronto.country, toronto.us_structured) == ("United States", True)   # US secondary

    norway = by_title["Datacenter Engineer - Norway"]
    assert (norway.country, norway.us_structured) == ("Norway", False)

    unknown = by_title["ML Research Scientist - Inference ML"]
    assert unknown.locations == ["United States and Canada"]
    assert (unknown.country, unknown.us_structured) == (None, None)  # left to the text parser
    assert "countries" not in unknown.extra

    no_id = by_title["Materials Program Manager (NPI)"]
    assert no_id.source_id == "cb256b75-db93-4ca4-a415-e1272741170b"  # taken from jobUrl
    assert (no_id.country, no_id.us_structured) == ("Taiwan", False)


def test_ashby_fetch_and_bad_response():
    http = FakeHttp({AS.format("etched"): fixture("ashby_board.json")})
    result = ashby.fetch(co("Etched", slug="etched"), http)
    assert result.total == 6 and result.info == {"slug": "etched"}
    assert http.calls == [AS.format("etched")]
    with pytest.raises(ValueError):
        ashby.parse(co(slug="x"), {"success": False})


# ------------------------------------------------------------------ with classify.py

def test_mixed_location_jobs_survive_classification():
    """Spec 7.1: several locations, none recognised as US or non-US -> kept,
    location_uncertain. The adapters must not leave a non-US Job.country,
    which classify would otherwise take as the verdict."""
    from scraper.classify import classify

    lever_job, = lever.parse(co("Acme", slug="acme"), [{
        "id": "l-1", "text": "Process Engineer", "country": "CA", "createdAt": 1797350658158,
        "hostedUrl": "https://jobs.lever.co/acme/l-1",
        "categories": {"commitment": "Full-time", "location": "Remote",
                       "allLocations": ["Remote", "Santa Clara"]}}])
    ashby_job, = ashby.parse(co("Acme", slug="acme"), {"jobs": [{
        "id": "a-1", "title": "Thermal Engineer", "isListed": True, "employmentType": "FullTime",
        "location": "Remote", "address": {"postalAddress": {"addressCountry": "Canada"}},
        "secondaryLocations": [{"location": "Santa Clara", "address": None}],
        "jobUrl": "https://jobs.ashbyhq.com/acme/a-1", "publishedAt": "2026-12-01T00:00:00Z"}]})

    for job in (lever_job, ashby_job):
        assert (job.country, job.us_structured) == (None, None)
        result = classify(job)
        assert result is not None, job.title
        assert result.location_uncertain
    assert lever_job.extra["primary_country"] == "CA"
    assert ashby_job.extra["countries"] == ["Canada"]

    # Control: one location in a structured non-US country is still dropped.
    single, = lever.parse(co("Acme", slug="acme"), [{
        "id": "l-2", "text": "Process Engineer", "country": "CA",
        "categories": {"location": "Remote", "allLocations": ["Remote"]}}])
    assert single.us_structured is False and classify(single) is None


# ------------------------------------------------------------------ SmartRecruiters

SR = "https://api.smartrecruiters.com/v1/companies/ExampleCo/postings?"


def test_smartrecruiters_disabled_until_robots_approved():
    http = FakeHttp()
    with pytest.raises(smartrecruiters.RobotsDisallowed):
        smartrecruiters.fetch(co(slug="ExampleCo"), http)
    with pytest.raises(smartrecruiters.RobotsDisallowed):
        smartrecruiters.validate(co(slug="ExampleCo"), http)
    assert http.calls == []                                           # no request made


def test_smartrecruiters_fetch_with_country_filter(monkeypatch):
    monkeypatch.setattr(smartrecruiters, "ROBOTS_APPROVED", True)
    page = fixture("smartrecruiters_postings.json")
    http = FakeHttp({SR + "limit=1&offset=0": {**page, "totalFound": 250, "content": page["content"][:1]},
                     SR + "limit=100&offset=0&country=us": page})
    result = smartrecruiters.fetch(co("Example", slug="ExampleCo"), http)
    assert http.calls == [SR + "limit=1&offset=0", SR + "limit=100&offset=0&country=us"]
    assert (result.total, result.us_total) == (250, 2)
    first, second = result.jobs
    assert first.source_id == "744000012345678" and first.title == "MEMS Process Engineer"
    assert first.url == "https://jobs.smartrecruiters.com/ExampleCo/744000012345678"
    assert first.locations == ["Plymouth, MI, US"]
    assert (first.country, first.us_structured) == ("US", True)
    assert first.posted == date(2026, 12, 1) and first.employment_type == "Full-time"
    assert (second.country, second.us_structured) == ("DE", False)
    assert second.employment_type == "Intern"


def test_smartrecruiters_pages_until_total(monkeypatch):
    monkeypatch.setattr(smartrecruiters, "ROBOTS_APPROVED", True)
    page = fixture("smartrecruiters_postings.json")
    one, two = page["content"]
    http = FakeHttp({SR + "limit=1&offset=0": {**page, "totalFound": 500},
                     SR + "limit=100&offset=0&country=us": {**page, "totalFound": 150, "content": [one]},
                     SR + "limit=100&offset=100&country=us": {**page, "totalFound": 150, "content": [two]}})
    result = smartrecruiters.fetch(co(slug="ExampleCo"), http)
    assert [j.source_id for j in result.jobs] == [one["id"], two["id"]]
    assert len(http.calls) == 3
    http.calls.clear()
    smartrecruiters.validate(co(slug="ExampleCo"), http)               # first page only
    assert len(http.calls) == 2


# ------------------------------------------------------------------ auto

@pytest.fixture
def cache(tmp_path, monkeypatch):
    path = tmp_path / "state" / "resolved_sources.json"
    monkeypatch.setattr(auto, "STATE_PATH", path)
    return path


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def switch_warnings(caplog):
    return [r.getMessage() for r in caplog.records
            if r.levelno == logging.WARNING and "board changed" in r.getMessage()]


def test_auto_resolution_order_and_cache_written(cache, caplog):
    http = FakeHttp({LV.format("b"): fixture("lever_postings.json")})
    with caplog.at_level(logging.INFO, logger="scraper.sources.auto"):
        result = auto.fetch(co("Acme", platform="auto", slugs=["a", "b"]), http)
    assert switch_warnings(caplog) == []                              # first resolution: info only
    assert any("Acme resolved to lever/b" in r.getMessage() for r in caplog.records)
    assert http.calls == [GH_JOBS.format("a"), LV.format("a"), AS.format("a"),
                          GH_JOBS.format("b"), LV.format("b")]
    assert result.info["resolved_platform"] == "lever"
    assert result.info["resolved_slug"] == "b"
    assert result.info["board_name"] is None
    assert len(result.jobs) == 4 and result.jobs[0].company == "Acme"
    entry = read(cache)["Acme"]
    assert (entry["platform"], entry["slug"], entry["board_name"]) == ("lever", "b", None)
    assert entry["resolved_on"]


def test_auto_greenhouse_wins_first_and_gets_board_name(cache):
    http = FakeHttp({GH_JOBS.format("a"): fixture("greenhouse_jobs.json"),
                     GH_BOARD.format("a"): fixture("greenhouse_board.json"),
                     LV.format("a"): fixture("lever_postings.json"),
                     AS.format("a"): fixture("ashby_board.json")})
    result = auto.fetch(co("SambaNova", platform="auto", slugs=["a"]), http)
    assert http.calls == [GH_JOBS.format("a"), GH_BOARD.format("a")]  # Lever/Ashby never tried
    assert result.info == {"slug": "a", "resolved_platform": "greenhouse",
                           "resolved_slug": "a", "board_name": "SambaNova"}
    assert read(cache)["SambaNova"]["board_name"] == "SambaNova"


def test_auto_uses_cache_without_probing(cache):
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"Acme": {"platform": "ashby", "slug": "b", "board_name": None,
                                          "resolved_on": "2026-12-01"}}), encoding="utf-8")
    http = FakeHttp({AS.format("b"): fixture("ashby_board.json")})
    result = auto.fetch(co("Acme", platform="auto", slugs=["a", "b"]), http)
    assert http.calls == [AS.format("b")]                             # one request, no probing
    assert result.info["resolved_platform"] == "ashby" and len(result.jobs) == 6
    assert read(cache)["Acme"]["resolved_on"] == "2026-12-01"        # untouched


def test_auto_reprobes_when_cached_board_404s(cache, caplog):
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"Acme": {"platform": "greenhouse", "slug": "a",
                                          "board_name": "Old", "resolved_on": "2026-01-01"}}),
                     encoding="utf-8")
    http = FakeHttp({AS.format("a"): fixture("ashby_board.json")})
    with caplog.at_level(logging.INFO, logger="scraper.sources.auto"):
        result = auto.fetch(co("Acme", platform="auto", slugs=["a"]), http)
    assert http.calls == [GH_JOBS.format("a"),                        # cached board: 404
                          GH_JOBS.format("a"), LV.format("a"), AS.format("a")]
    assert result.info["resolved_platform"] == "ashby"
    assert read(cache)["Acme"]["platform"] == "ashby"
    assert switch_warnings(caplog) == ["Acme: board changed from greenhouse/a to ashby/a "
                                       "(board name: unknown); check it is the right company "
                                       "before pinning"]


def test_auto_cache_ignored_when_slug_no_longer_listed(cache):
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"Acme": {"platform": "ashby", "slug": "old", "board_name": None}}),
                     encoding="utf-8")
    http = FakeHttp({LV.format("new"): []})
    result = auto.fetch(co("Acme", platform="auto", slugs=["new"]), http)
    assert AS.format("old") not in http.calls
    assert result.info["resolved_slug"] == "new" and result.jobs == []  # an empty board is valid
    assert read(cache)["Acme"]["slug"] == "new"


def test_auto_nothing_found_raises_and_clears_cache(cache):
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"Acme": {"platform": "lever", "slug": "a", "board_name": None},
                                 "Other": {"platform": "ashby", "slug": "o", "board_name": None}}),
                     encoding="utf-8")
    http = FakeHttp()
    with pytest.raises(auto.NotResolved, match="greenhouse/a: HTTP 404"):
        auto.fetch(co("Acme", platform="auto", slugs=["a"]), http)
    assert read(cache) == {"Other": {"platform": "ashby", "slug": "o", "board_name": None}}


def test_auto_server_error_stops_probe_without_caching(cache):
    http = FakeHttp({GH_JOBS.format("a"): 503, LV.format("a"): fixture("lever_postings.json")})
    with pytest.raises(HttpError) as err:
        auto.fetch(co("Acme", platform="auto", slugs=["a"]), http)
    assert err.value.status == 503
    assert http.calls == [GH_JOBS.format("a")]                        # never skipped past a 5xx
    assert not cache.exists()


def test_auto_cached_board_server_error_is_not_reprobed(cache):
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"Acme": {"platform": "lever", "slug": "a", "board_name": None}}),
                     encoding="utf-8")
    http = FakeHttp({LV.format("a"): 502})
    with pytest.raises(HttpError):
        auto.fetch(co("Acme", platform="auto", slugs=["a"]), http)
    assert http.calls == [LV.format("a")]
    assert read(cache)["Acme"]["slug"] == "a"                         # kept


def test_auto_validate_and_corrupt_cache(cache):
    cache.parent.mkdir(parents=True)
    cache.write_text("{not json", encoding="utf-8")
    http = FakeHttp({AS.format("a"): fixture("ashby_board.json")})
    result = auto.validate(co("Acme", platform="auto", slugs="a"), http)
    assert result.info["resolved_platform"] == "ashby"
    assert read(cache)["Acme"]["slug"] == "a"


def test_auto_prefers_a_board_with_postings_over_an_empty_one(cache):
    http = FakeHttp({GH_JOBS.format("a"): {"jobs": [], "meta": {"total": 0}},
                     GH_BOARD.format("a"): {"name": "Old board"},
                     AS.format("b"): fixture("ashby_board.json")})
    result = auto.fetch(co("Acme", platform="auto", slugs=["a", "b"]), http)
    assert result.info["resolved_platform"] == "ashby" and result.info["resolved_slug"] == "b"
    assert len(result.jobs) == 6
    assert GH_BOARD.format("a") not in http.calls                     # no name lookup for the loser
    assert read(cache)["Acme"]["platform"] == "ashby"


def test_auto_falls_back_to_first_empty_board(cache):
    http = FakeHttp({LV.format("a"): [],
                     AS.format("b"): {"jobs": [], "apiVersion": "1"}})
    result = auto.fetch(co("Acme", platform="auto", slugs=["a", "b"]), http)
    assert result.jobs == []
    assert (result.info["resolved_platform"], result.info["resolved_slug"]) == ("lever", "a")
    assert http.calls == [GH_JOBS.format("a"), LV.format("a"), AS.format("a"),
                          GH_JOBS.format("b"), LV.format("b"), AS.format("b")]
    assert read(cache)["Acme"]["slug"] == "a"


def test_auto_reprobes_cached_empty_board_and_switches(cache, caplog):
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"Acme": {"platform": "ashby", "slug": "a",
                                          "board_name": None, "resolved_on": "2026-01-01"}}),
                     encoding="utf-8")
    http = FakeHttp({AS.format("a"): {"jobs": [], "apiVersion": "1"},
                     GH_JOBS.format("b"): fixture("greenhouse_jobs.json"),
                     GH_BOARD.format("b"): {"name": "Other Co"}})
    with caplog.at_level(logging.INFO, logger="scraper.sources.auto"):
        result = auto.fetch(co("Acme", platform="auto", slugs=["a", "b"]), http)
    assert http.calls == [AS.format("a"),                             # cached board: empty
                          GH_JOBS.format("a"), LV.format("a"),        # re-probe; ashby/a not re-requested
                          GH_JOBS.format("b"), GH_BOARD.format("b")]
    assert result.info == {"slug": "b", "resolved_platform": "greenhouse",
                           "resolved_slug": "b", "board_name": "Other Co"}
    assert len(result.jobs) == 4
    assert read(cache)["Acme"]["platform"] == "greenhouse"
    assert switch_warnings(caplog) == ["Acme: board changed from ashby/a to greenhouse/b "
                                       "(board name: Other Co); check it is the right company "
                                       "before pinning"]


def test_auto_cached_empty_board_kept_when_nothing_better(cache, caplog):
    cache.parent.mkdir(parents=True)
    old = {"platform": "lever", "slug": "b", "board_name": None, "resolved_on": "2026-01-01"}
    cache.write_text(json.dumps({"Acme": old}), encoding="utf-8")
    http = FakeHttp({GH_JOBS.format("a"): {"jobs": [], "meta": {"total": 0}},   # earlier, also empty
                     LV.format("b"): []})
    with caplog.at_level(logging.INFO, logger="scraper.sources.auto"):
        result = auto.fetch(co("Acme", platform="auto", slugs=["a", "b"]), http)
    assert result.jobs == [] and result.info["resolved_slug"] == "b"
    assert read(cache)["Acme"] == old                                 # unchanged
    assert GH_BOARD.format("a") not in http.calls                     # no entry built for the loser
    assert not any("resolved to" in r.getMessage() for r in caplog.records)
    assert switch_warnings(caplog) == []


def test_auto_cached_empty_greenhouse_board_kept_without_name_lookup(cache, caplog):
    cache.parent.mkdir(parents=True)
    old = {"platform": "greenhouse", "slug": "a", "board_name": "Acme", "resolved_on": "2026-01-01"}
    cache.write_text(json.dumps({"Acme": old}), encoding="utf-8")
    http = FakeHttp({GH_JOBS.format("a"): {"jobs": [], "meta": {"total": 0}}})
    with caplog.at_level(logging.INFO, logger="scraper.sources.auto"):
        result = auto.fetch(co("Acme", platform="auto", slugs=["a"]), http)
    assert http.calls == [GH_JOBS.format("a"), LV.format("a"), AS.format("a")]   # no /v1/boards/a
    assert result.jobs == [] and result.info["board_name"] == "Acme"
    assert read(cache)["Acme"] == old
    assert switch_warnings(caplog) == []


def test_auto_cached_empty_board_kept_when_reprobe_errors(cache):
    cache.parent.mkdir(parents=True)
    old = {"platform": "ashby", "slug": "a", "board_name": None, "resolved_on": "2026-01-01"}
    cache.write_text(json.dumps({"Acme": old}), encoding="utf-8")
    http = FakeHttp({AS.format("a"): {"jobs": [], "apiVersion": "1"}, GH_JOBS.format("a"): 503})
    result = auto.fetch(co("Acme", platform="auto", slugs=["a"]), http)
    assert result.jobs == [] and result.info["resolved_platform"] == "ashby"
    assert read(cache)["Acme"] == old


def test_auto_configure_sets_cache_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(auto, "STATE_PATH", auto.STATE_PATH)          # restored after the test
    path = auto.configure(tmp_path / "somewhere" / "state")
    assert path == tmp_path / "somewhere" / "state" / "resolved_sources.json"
    assert auto.STATE_PATH == path
    auto.fetch(co("Acme", platform="auto", slugs=["a"]), FakeHttp({LV.format("a"): []}))
    assert read(path)["Acme"]["platform"] == "lever"


def test_conftest_keeps_cache_out_of_the_repo():
    repo_state = Path(__file__).resolve().parents[1] / "state"
    assert repo_state not in Path(auto.STATE_PATH).resolve().parents


def test_auto_needs_slugs(cache):
    with pytest.raises(ValueError):
        auto.fetch(co("Acme", platform="auto"), FakeHttp())


def test_auto_cache_writes_are_thread_safe_and_atomic(cache):
    def work(i):
        auto._set(f"Co{i}", {"platform": "ashby", "slug": f"s{i}", "board_name": None})

    threads = [threading.Thread(target=work, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    data = read(cache)
    assert sorted(data) == sorted(f"Co{i}" for i in range(20))
    assert [p.name for p in cache.parent.iterdir()] == ["resolved_sources.json"]  # no temp files left
