"""pipeline.run with fake adapters: failures, partial runs, details, host grouping."""
import json
import threading
import time
from datetime import date, datetime, timedelta, timezone

import pytest

import scraper.sources
from scraper import pipeline
from scraper.sources import auto
from scraper.http import MAX_PARALLEL_HOSTS
from scraper.models import FetchResult, Job

D0 = date(2026, 12, 1)
D1 = D0 + timedelta(days=1)


def now_of(day):
    return datetime(day.year, day.month, day.day, 11, 17, tzinfo=timezone.utc)


def mkjob(company, sid, title="Process Engineer", loc="Boise, ID", **kw):
    return Job(company=company, category="chipmakers", source_id=str(sid), title=title,
               url=f"https://example.com/{company}/{sid}", locations=[loc] if loc else [], **kw)


class Fake:
    """Adapter whose jobs (or error) can be changed between runs."""

    def __init__(self, name, jobs=(), error=None):
        self.name, self.jobs, self.error = name, list(jobs), error
        self.calls = 0

    def fetch(self, company, http):
        self.calls += 1
        if self.error:
            raise self.error
        return FetchResult(jobs=[Job(**{**j.__dict__, "locations": list(j.locations)})
                                 for j in self.jobs],
                           total=len(self.jobs) + 5, info={"resolved": self.name.lower()})


@pytest.fixture
def adapters(monkeypatch):
    registry = {}

    def get_adapter(platform, company=None):
        if company["name"] not in registry:
            raise ValueError(f"unknown platform {platform!r}")
        return registry[company["name"]]

    monkeypatch.setattr(scraper.sources, "get_adapter", get_adapter)
    return registry


def company(name, platform="workday", **kw):
    c = {"name": name, "category": "chipmakers", "platform": platform}
    if platform == "workday":
        c["host"] = f"{name.lower()}.wd1.myworkdayjobs.com"
        c["site"] = "External"
    c.update(kw)
    return c


def read(root, name):
    return json.loads((root / "site" / "data" / name).read_text(encoding="utf-8"))


def job_ids(root):
    return [j["id"] for j in read(root, "jobs.json")["jobs"]]


def status_of(root):
    return {c["name"]: c for c in read(root, "status.json")["companies"]}


def run(companies, root, day=D0, **kw):
    return pipeline.run(companies, None, day, root, now=now_of(day), **kw)


# ---------------------------------------------------------------- failures

def test_failing_company_does_not_stop_others(tmp_path, adapters):
    adapters["Acme"] = Fake("Acme", [mkjob("Acme", 1), mkjob("Acme", 2, title="Sales Manager"),
                                     mkjob("Acme", 3, loc="Hsinchu, Taiwan")])
    adapters["Boom"] = Fake("Boom", error=RuntimeError("boom"))
    adapters["Beta"] = Fake("Beta", [mkjob("Beta", 1, title="Thermal Engineer")])
    comps = [company("Acme"), company("Boom"), company("Beta", "greenhouse", slug="beta")]
    summary = run(comps, tmp_path)

    assert job_ids(tmp_path) == ["Acme:1", "Beta:1"]
    st = status_of(tmp_path)
    assert st["Boom"]["ok"] is False and st["Boom"]["error"] == "RuntimeError: boom"
    assert st["Acme"]["ok"] is True
    assert (st["Acme"]["total"], st["Acme"]["fetched"], st["Acme"]["us"],
            st["Acme"]["matched"]) == (8, 3, 2, 1)
    assert st["Acme"]["source"]["resolved"] == "acme"
    assert st["Acme"]["last_success"] == "2026-12-01T11:17:00Z"
    assert summary["errors"] == {"Boom": "RuntimeError: boom"}
    assert summary["totals"]["ok"] == 2 and summary["totals"]["failed"] == 1
    assert summary["totals"]["exported"] == 2
    assert summary["companies"]["Acme"]["matched"] == 1


def test_lone_surrogate_in_title_does_not_break_the_run(tmp_path, adapters):
    adapters["Acme"] = Fake("Acme", [mkjob("Acme", 1, title="Etch Engineer \ud83d")])
    adapters["Beta"] = Fake("Beta", [mkjob("Beta", 1)])
    summary = run([company("Acme"), company("Beta")], tmp_path)
    assert summary["errors"] == {}
    jobs = {j["id"]: j for j in read(tmp_path, "jobs.json")["jobs"]}
    assert jobs["Acme:1"]["title"] == "Etch Engineer \ufffd" and "Beta:1" in jobs
    assert (tmp_path / "state" / "seen.json").exists()
    assert (tmp_path / "site" / "data" / "feed.xml").exists()


def test_auto_cache_follows_root(tmp_path, adapters):
    run([], tmp_path)
    assert auto.STATE_PATH == tmp_path / "state" / auto.CACHE_FILE


def test_unknown_platform_is_a_failed_company(tmp_path, adapters):
    adapters["Acme"] = Fake("Acme", [mkjob("Acme", 1)])
    summary = run([company("Acme"), company("Nope", "custom", adapter="nope")], tmp_path)
    assert "Nope" in summary["errors"]
    assert job_ids(tmp_path) == ["Acme:1"]


def test_failed_company_keeps_its_jobs(tmp_path, adapters):
    adapters["Acme"] = Fake("Acme", [mkjob("Acme", 1)])
    adapters["Beta"] = Fake("Beta", [mkjob("Beta", 1), mkjob("Beta", 2)])
    comps = [company("Acme"), company("Beta")]
    run(comps, tmp_path, D0)
    seen_before = json.loads((tmp_path / "state" / "seen.json").read_text(encoding="utf-8"))

    adapters["Beta"].error = RuntimeError("HTTP 503")
    run(comps, tmp_path, D1)
    assert job_ids(tmp_path) == ["Acme:1", "Beta:1", "Beta:2"]
    seen = json.loads((tmp_path / "state" / "seen.json").read_text(encoding="utf-8"))
    for key in ("Beta:1", "Beta:2"):
        assert seen["jobs"][key] == seen_before["jobs"][key]      # untouched, not closed
    assert seen["jobs"]["Acme:1"]["last_seen"] == "2026-12-02"
    st = status_of(tmp_path)["Beta"]
    assert st["ok"] is False and st["error"] == "RuntimeError: HTTP 503"
    assert st["last_success"] == "2026-12-01T11:17:00Z"
    assert st["matched"] == 2
    assert read(tmp_path, "closed.json")["jobs"] == []


def test_successful_company_closes_missing_jobs(tmp_path, adapters):
    adapters["Acme"] = Fake("Acme", [mkjob("Acme", 1), mkjob("Acme", 2)])
    run([company("Acme")], tmp_path, D0)
    adapters["Acme"].jobs = [mkjob("Acme", 2), mkjob("Acme", 3)]
    summary = run([company("Acme")], tmp_path, D1)
    assert job_ids(tmp_path) == ["Acme:2", "Acme:3"]
    closed = read(tmp_path, "closed.json")["jobs"]
    assert [(j["id"], j["closed_on"]) for j in closed] == [("Acme:1", "2026-12-02")]
    jobs = {j["id"]: j for j in read(tmp_path, "jobs.json")["jobs"]}
    assert jobs["Acme:2"]["is_new"] is False      # baseline job
    assert jobs["Acme:3"]["is_new"] is True       # appeared after the baseline
    assert summary["companies"]["Acme"]["new"] == 1
    assert summary["companies"]["Acme"]["closed"] == 1
    feed = (tmp_path / "site" / "data" / "feed.xml").read_text(encoding="utf-8")
    assert "Acme:3" in feed and "Acme:2" not in feed


# ---------------------------------------------------------------- partial runs

def test_only_run_keeps_other_companies(tmp_path, adapters):
    """`--only Acme` passes one company; Beta's jobs and status must survive."""
    adapters["Acme"] = Fake("Acme", [mkjob("Acme", 1)])
    adapters["Beta"] = Fake("Beta", [mkjob("Beta", 1)])
    manual = company("Amkor", "manual", careers_url="https://amkor.example/")
    run([company("Acme"), company("Beta"), manual], tmp_path, D0)
    beta_status = status_of(tmp_path)["Beta"]

    adapters["Acme"].jobs = [mkjob("Acme", 1), mkjob("Acme", 2)]
    run([company("Acme")], tmp_path, D1)          # no companies.yaml in tmp root
    assert job_ids(tmp_path) == ["Acme:1", "Acme:2", "Beta:1"]
    st = status_of(tmp_path)
    assert list(st) == ["Acme", "Beta", "Amkor"]
    assert st["Beta"] == beta_status
    assert st["Amkor"]["manual"] is True
    assert st["Acme"]["last_run"] == "2026-12-02T11:17:00Z"
    seen = json.loads((tmp_path / "state" / "seen.json").read_text(encoding="utf-8"))
    assert seen["jobs"]["Beta:1"]["closed_on"] is None
    assert seen["jobs"]["Beta:1"]["last_seen"] == "2026-12-01"
    assert adapters["Beta"].calls == 1


def test_only_run_with_config_file(tmp_path, adapters):
    adapters["Acme"] = Fake("Acme", [mkjob("Acme", 1)])
    adapters["Beta"] = Fake("Beta", [mkjob("Beta", 1)])
    adapters["Gone"] = Fake("Gone", [mkjob("Gone", 1)])
    run([company("Acme"), company("Beta"), company("Gone")], tmp_path, D0)

    import yaml
    (tmp_path / "config").mkdir()
    config = [company("Acme"), company("Beta"), company("Cee"),
              company("Amkor", "manual", careers_url="https://amkor.example/")]
    (tmp_path / "config" / "companies.yaml").write_text(yaml.safe_dump(config),
                                                        encoding="utf-8")
    run([company("Acme")], tmp_path, D1)
    # Gone was removed from the config: not on the site any more.
    assert job_ids(tmp_path) == ["Acme:1", "Beta:1"]
    st = status_of(tmp_path)
    assert list(st) == ["Acme", "Beta", "Cee", "Amkor"]
    assert st["Beta"]["ok"] is True and st["Beta"]["last_success"] == "2026-12-01T11:17:00Z"
    assert st["Cee"]["ok"] is None and st["Cee"]["manual"] is False
    assert st["Amkor"]["manual"] is True
    assert read(tmp_path, "status.json")["summary"]["not_run"] == 1


def test_all_companies_argument(tmp_path, adapters):
    adapters["Acme"] = Fake("Acme", [mkjob("Acme", 1)])
    adapters["Beta"] = Fake("Beta", [mkjob("Beta", 1)])
    run([company("Acme"), company("Beta")], tmp_path, D0)
    run([company("Acme")], tmp_path, D1,
        all_companies=[company("Acme"), company("Beta", "manual", careers_url="https://b/")])
    assert job_ids(tmp_path) == ["Acme:1"]       # Beta is manual now
    assert status_of(tmp_path)["Beta"]["manual"] is True


def test_manual_companies_are_not_fetched(tmp_path, adapters):
    adapters["Amkor"] = Fake("Amkor", [mkjob("Amkor", 1)])
    summary = run([company("Amkor", "manual", careers_url="https://amkor.example/")], tmp_path)
    assert adapters["Amkor"].calls == 0
    assert summary["manual"] == ["Amkor"]
    st = status_of(tmp_path)["Amkor"]
    assert st["platform"] == "manual" and st["careers_url"] == "https://amkor.example/"
    assert job_ids(tmp_path) == []


# ---------------------------------------------------------------- details

class DetailFake(Fake):
    def __init__(self, *a, fail_ids=(), **kw):
        super().__init__(*a, **kw)
        self.detail_calls = []
        self.fail_ids = set(fail_ids)

    def fetch_details(self, company, job, http):
        self.detail_calls.append(job.source_id)
        if job.source_id in self.fail_ids:
            raise RuntimeError("detail 500")
        return {"startDate": "2026-11-01", "timeType": "Full time"}

    @staticmethod
    def apply_details(job, details):
        if details.get("startDate"):
            job.posted = date.fromisoformat(details["startDate"])


def test_details_fetched_once_for_matching_jobs(tmp_path, adapters):
    fake = DetailFake("Acme", [mkjob("Acme", 1), mkjob("Acme", 2, title="Sales Manager"),
                               mkjob("Acme", 3), mkjob("Acme", 4, loc="Penang, Malaysia")],
                      fail_ids={"3"})
    adapters["Acme"] = fake
    summary = run([company("Acme")], tmp_path, D0)
    assert sorted(fake.detail_calls) == ["1", "3"]          # only matching US jobs
    assert summary["companies"]["Acme"]["details_fetched"] == 1
    assert summary["companies"]["Acme"]["details_failed"] == 1
    jobs = {j["id"]: j for j in read(tmp_path, "jobs.json")["jobs"]}
    assert jobs["Acme:1"]["posted"] == "2026-11-01"         # details applied
    assert jobs["Acme:3"]["posted"] is None                 # still exported without details

    fake.detail_calls.clear()
    fake.fail_ids.clear()
    run([company("Acme")], tmp_path, D1)
    assert fake.detail_calls == ["3"]                       # cached for 1; retried for 3
    jobs = {j["id"]: j for j in read(tmp_path, "jobs.json")["jobs"]}
    assert jobs["Acme:1"]["posted"] == "2026-11-01"         # applied from the cache
    assert jobs["Acme:3"]["posted"] == "2026-11-01"


def test_details_not_refetched_for_jobs_they_ruled_out(tmp_path, adapters):
    class MovesAbroad(DetailFake):
        def fetch_details(self, company, job, http):
            self.detail_calls.append(job.source_id)
            return {"location": "Hsinchu, Taiwan"}

        @staticmethod
        def apply_details(job, details):
            if details.get("location"):
                job.locations = [details["location"]]

    fake = MovesAbroad("Acme", [mkjob("Acme", 1, loc="2 Locations"), mkjob("Acme", 2)])
    adapters["Acme"] = fake
    run([company("Acme")], tmp_path, D0)
    assert sorted(fake.detail_calls) == ["1", "2"]
    assert job_ids(tmp_path) == []                 # both moved abroad by their details
    fake.detail_calls.clear()
    run([company("Acme")], tmp_path, D1)
    assert fake.detail_calls == []                 # details remembered
    assert job_ids(tmp_path) == []
    assert read(tmp_path, "closed.json")["jobs"] == []


def test_no_details_flag(tmp_path, adapters):
    fake = DetailFake("Acme", [mkjob("Acme", 1)])
    adapters["Acme"] = fake
    run([company("Acme")], tmp_path, D0, details=False)
    assert fake.detail_calls == []
    assert job_ids(tmp_path) == ["Acme:1"]


# ---------------------------------------------------------------- hosts

def test_host_key():
    assert pipeline.host_key({"platform": "workday", "host": "Micron.wd1.myworkdayjobs.com"}) \
        == "micron.wd1.myworkdayjobs.com"
    board = pipeline.host_key({"platform": "greenhouse", "slug": "x"})
    assert board == pipeline.host_key({"platform": "auto", "slugs": ["x"]}) \
        == pipeline.host_key({"platform": "lever"}) == pipeline.host_key({"platform": "ashby"})
    assert pipeline.host_key({"platform": "smartrecruiters"}) == "api.smartrecruiters.com"
    assert pipeline.host_key({"platform": "custom", "adapter": "tsmc",
                              "careers_url": "https://careers.tsmc.com/x"}) == "careers.tsmc.com"


def test_same_host_never_in_parallel(tmp_path, adapters):
    lock = threading.Lock()
    active: dict[str, int] = {}
    overlap = []
    peak = [0]

    class Slow(Fake):
        def fetch(self, company, http):
            host = pipeline.host_key(company)
            with lock:
                active[host] = active.get(host, 0) + 1
                if active[host] > 1:
                    overlap.append(host)
                peak[0] = max(peak[0], sum(active.values()))
            time.sleep(0.05)
            with lock:
                active[host] -= 1
            return super().fetch(company, http)

    comps = []
    for i in range(10):
        name = f"C{i}"
        adapters[name] = Slow(name, [mkjob(name, 1)])
        # C0..C4 share one host; the rest have their own
        comps.append(company(name, host="shared.example" if i < 5 else f"h{i}.example"))
    for i in range(3):
        name = f"S{i}"
        adapters[name] = Slow(name, [mkjob(name, 1)])
        comps.append(company(name, "greenhouse" if i else "auto", slug=name.lower()))
    summary = run(comps, tmp_path)
    assert summary["totals"]["ok"] == 13
    assert overlap == []
    assert 1 < peak[0] <= MAX_PARALLEL_HOSTS
    assert len(job_ids(tmp_path)) == 13


def test_duplicate_source_ids_are_deduped(tmp_path, adapters):
    adapters["Acme"] = Fake("Acme", [mkjob("Acme", 1), mkjob("Acme", 1)])
    summary = run([company("Acme")], tmp_path)
    assert summary["companies"]["Acme"]["fetched"] == 1
    assert job_ids(tmp_path) == ["Acme:1"]


def test_filters_from_root_config(tmp_path, adapters):
    from scraper.classify import DEFAULT_FILTERS
    (tmp_path / "config").mkdir()
    text = DEFAULT_FILTERS.read_text(encoding="utf-8")
    (tmp_path / "config" / "filters.yaml").write_text(
        text.replace("exclude: [technician,", "exclude: [technician, etch,"), encoding="utf-8")
    adapters["Acme"] = Fake("Acme", [mkjob("Acme", 1, title="Etch Engineer"),
                                     mkjob("Acme", 2, title="Thermal Engineer")])
    run([company("Acme")], tmp_path)
    assert job_ids(tmp_path) == ["Acme:2"]


# ---------------------------------------------------------------- 0-postings guard

def test_zero_postings_guard(tmp_path, adapters):
    adapters["Acme"] = Fake("Acme", [mkjob("Acme", 1), mkjob("Acme", 2)])
    run([company("Acme")], tmp_path, D0)
    adapters["Acme"].jobs = []
    for i in (1, 2):
        summary = run([company("Acme")], tmp_path, D0 + timedelta(days=i))
        err = summary["errors"]["Acme"]
        assert err.startswith("source returned 0 postings (had 2 open); nothing closed")
        assert job_ids(tmp_path) == ["Acme:1", "Acme:2"]
        st = status_of(tmp_path)["Acme"]
        assert st["ok"] is False and st["last_success"] == "2026-12-01T11:17:00Z"
    summary = run([company("Acme")], tmp_path, D0 + timedelta(days=3))   # third empty run
    assert summary["errors"] == {} and summary["companies"]["Acme"]["closed"] == 2
    assert job_ids(tmp_path) == []
    assert status_of(tmp_path)["Acme"]["ok"] is True


def test_zero_postings_guard_resets(tmp_path, adapters):
    adapters["Acme"] = Fake("Acme", [mkjob("Acme", 1)])
    run([company("Acme")], tmp_path, D0)
    adapters["Acme"].jobs = []
    run([company("Acme")], tmp_path, D0 + timedelta(days=1))
    run([company("Acme")], tmp_path, D0 + timedelta(days=2))
    adapters["Acme"].jobs = [mkjob("Acme", 1)]
    run([company("Acme")], tmp_path, D0 + timedelta(days=3))   # back: counter reset
    adapters["Acme"].jobs = []
    summary = run([company("Acme")], tmp_path, D0 + timedelta(days=4))
    assert "Acme" in summary["errors"]                          # guarded again
    assert job_ids(tmp_path) == ["Acme:1"]


def test_empty_first_run_is_not_the_baseline(tmp_path, adapters):
    adapters["Acme"] = Fake("Acme", [])
    summary = run([company("Acme")], tmp_path, D0)
    assert summary["errors"] == {}                              # nothing open: accepted
    adapters["Acme"].jobs = [mkjob("Acme", 1)]
    run([company("Acme")], tmp_path, D1)
    jobs = read(tmp_path, "jobs.json")["jobs"]
    assert [(j["id"], j["is_new"]) for j in jobs] == [("Acme:1", False)]   # baseline


def test_sharp_drop_is_logged(tmp_path, adapters, caplog):
    adapters["Acme"] = Fake("Acme", [mkjob("Acme", i) for i in range(10)])
    run([company("Acme")], tmp_path, D0)
    adapters["Acme"].jobs = [mkjob("Acme", 1), mkjob("Acme", 2)]
    with caplog.at_level("WARNING", logger="scraper.pipeline"):
        summary = run([company("Acme")], tmp_path, D1)
    assert summary["errors"] == {}                              # a warning, not a failure
    assert any("under 30% of the last good run (10)" in m for m in caplog.messages)


def test_lone_surrogate_in_source_id_gives_a_stable_key(tmp_path, adapters):
    adapters["Acme"] = Fake("Acme", [mkjob("Acme", "JR\ud83d1")])
    run([company("Acme")], tmp_path, D0)
    summary = run([company("Acme")], tmp_path, D1)
    assert job_ids(tmp_path) == ["Acme:JR\ufffd1"]
    row = summary["companies"]["Acme"]
    assert (row["new"], row["closed"]) == (0, 0)          # no churn on the second run
    assert read(tmp_path, "closed.json")["jobs"] == []
