"""site/data output: jobs.json, status.json, closed.json, feed.xml (spec section 9)."""
import json
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone

from scraper import export
from scraper.classify import Classification
from scraper.models import Job

NOW = datetime(2026, 12, 22, 11, 17, 5, tzinfo=timezone.utc)


def rec(i, company="Acme", type_="Full-time", tags=("A",), is_new=False, **kw):
    r = {"id": f"{company}:{i}", "company": company, "category": "chipmakers",
         "title": f"Etch Engineer {i}", "url": f"https://example.com/{i}",
         "location": "Boise, ID", "state": "ID", "location_uncertain": False, "type": type_,
         "tags": list(tags), "posted": "2026-12-20", "posted_label": "Posted 2 Days Ago",
         "first_seen": "2026-12-20", "is_new": is_new}
    r.update(kw)
    return r


def test_make_record():
    job = Job(company="Acme", category="chipmakers", source_id="JR1", title="Etch Engineer",
              url="https://example.com/JR1", locations=["Boise, ID"], posted=date(2026, 12, 20),
              posted_label="Posted 2 Days Ago", extra={"description": "long text"})
    cls = Classification(type="Full-time", tags=["A"], state="ID", location="Boise, ID",
                         location_uncertain=False)
    r = export.make_record("Acme:JR1", {"name": "Acme", "category": "chipmakers"}, job, cls)
    assert r == {"id": "Acme:JR1", "company": "Acme", "category": "chipmakers",
                 "title": "Etch Engineer", "url": "https://example.com/JR1",
                 "location": "Boise, ID", "state": "ID", "location_uncertain": False,
                 "type": "Full-time", "tags": ["A"], "posted": "2026-12-20",
                 "posted_label": "Posted 2 Days Ago"}


def test_make_record_sanitizes_lone_surrogates(tmp_path):
    job = Job(company="Acme", category="chipmakers", source_id="1",
              title="Etch Engineer \ud83d", url="https://example.com/1")
    cls = Classification(type="Full-time", tags=["A"], state=None, location="Austin \udc00",
                         location_uncertain=False)
    r = export.make_record("Acme:1", {"name": "Acme"}, job, cls)
    assert r["title"] == "Etch Engineer \ufffd" and r["location"] == "Austin \ufffd"
    p = tmp_path / "jobs.json"
    export.write_jobs(p, [{**r, "first_seen": "2026-12-01", "is_new": False}], NOW)
    assert json.loads(p.read_text(encoding="utf-8"))["jobs"][0]["title"] == "Etch Engineer \ufffd"


def test_jobs_json_size_warning(tmp_path, caplog):
    jobs = [rec(i, title="x" * 400) for i in range(5000)]
    with caplog.at_level("WARNING", logger="scraper.export"):
        export.write_jobs(tmp_path / "jobs.json", jobs, NOW)
    assert any("2 MB" in m for m in caplog.messages)
    caplog.clear()
    with caplog.at_level("WARNING", logger="scraper.export"):
        export.write_jobs(tmp_path / "jobs.json", jobs[:10], NOW)
    assert caplog.messages == []


def test_jobs_json(tmp_path):
    jobs = [rec(2, type_="Intern", tags=("A", "B"), is_new=True),
            rec(1, tags=("General engineering", "New grad")),
            rec(3, type_="Other", description="should not be exported")]
    p = tmp_path / "jobs.json"
    export.write_jobs(p, jobs, NOW)
    text = p.read_text(encoding="utf-8")
    data = json.loads(text)
    assert data["generated_at"] == "2026-12-22T11:17:05Z"
    assert [j["id"] for j in data["jobs"]] == ["Acme:1", "Acme:2", "Acme:3"]
    assert all(set(j) == set(export.JOB_FIELDS) for j in data["jobs"])
    assert "description" not in text
    assert data["counts"] == {
        "total": 3, "new": 1, "new_grad": 1,
        "by_type": {"Full-time": 1, "Intern": 1, "Other": 1},
        "by_group": {"A": 2, "B": 1, "General engineering": 1},
    }
    # compact, one job per line
    assert ": " not in text and ", " not in text.replace("Boise, ID", "")
    assert len(text.splitlines()) == 3 + 3


def test_jobs_json_empty(tmp_path):
    p = tmp_path / "jobs.json"
    export.write_jobs(p, [], NOW)
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["jobs"] == [] and data["counts"]["total"] == 0
    assert data["counts"]["by_type"] == {"Full-time": 0, "Intern": 0, "Other": 0}


def test_jobs_json_size_budget(tmp_path):
    jobs = [rec(i, title="Senior Process Integration Engineer, Advanced Packaging Development",
                url=f"https://acme.wd1.myworkdayjobs.com/en-US/External/job/Boise-ID/"
                    f"Senior-Process-Engineer_JR{i:06d}")
            for i in range(4000)]
    p = tmp_path / "jobs.json"
    export.write_jobs(p, jobs, NOW)
    assert p.stat().st_size < 2_000_000


def test_closed_json(tmp_path):
    closed = [rec(1, closed_on="2026-12-01", last_seen="2026-11-30"),
              rec(2, closed_on="2026-12-10", last_seen="2026-12-09")]
    p = tmp_path / "closed.json"
    export.write_closed(p, closed, NOW)
    data = json.loads(p.read_text(encoding="utf-8"))
    assert [j["id"] for j in data["jobs"]] == ["Acme:2", "Acme:1"]
    assert data["jobs"][0]["closed_on"] == "2026-12-10"
    assert data["jobs"][0]["last_seen"] == "2026-12-09"


def test_status():
    companies = [
        export.company_status({"name": "Acme", "category": "chipmakers", "platform": "workday",
                               "host": "acme.wd1.myworkdayjobs.com", "tenant": "acme",
                               "site": "External"},
                              ok=True, info={"site": "External", "us_facet": "abc"}, total=900,
                              fetched=300, us=300, duration_s=12.345,
                              last_success="2026-12-22T11:00:00Z",
                              last_run="2026-12-22T11:00:00Z"),
        export.company_status({"name": "Beta", "category": "startups", "platform": "auto",
                               "slugs": ["beta"]},
                              ok=False, error="HttpError: HTTP 404", last_success=None),
        export.company_status({"name": "Amkor", "category": "packaging_test",
                               "platform": "manual", "careers_url": "https://amkor.example/"},
                              ok=None),
    ]
    jobs = [rec(1, type_="Intern", is_new=True), rec(2), rec(3, type_="Other")]
    status = export.build_status(companies, jobs, NOW)
    acme, beta, amkor = status["companies"]
    assert list(acme) == list(export.STATUS_FIELDS)
    assert acme["careers_url"] == "https://acme.wd1.myworkdayjobs.com/External"
    assert acme["source"] == {"host": "acme.wd1.myworkdayjobs.com", "tenant": "acme",
                              "site": "External", "us_facet": "abc"}
    assert (acme["ok"], acme["total"], acme["fetched"], acme["us"]) == (True, 900, 300, 300)
    assert (acme["matched"], acme["full_time"], acme["interns"], acme["other"],
            acme["new"]) == (3, 1, 1, 1, 1)
    assert acme["duration_s"] == 12.3
    assert beta["ok"] is False and beta["error"] == "HttpError: HTTP 404"
    assert beta["matched"] == 0 and beta["source"] == {"slugs": ["beta"]}
    assert amkor["manual"] is True and amkor["ok"] is None and amkor["matched"] is None
    assert amkor["careers_url"] == "https://amkor.example/"
    assert status["summary"] == {"companies": 3, "ok": 1, "failed": 1, "manual": 1,
                                 "not_run": 0, "jobs": 3}


def test_status_file_is_json(tmp_path):
    p = tmp_path / "status.json"
    entry = export.company_status({"name": "Acme", "platform": "workday"}, ok=True,
                                  info={"when": date(2026, 12, 1)})
    export.write_status(p, export.build_status([entry], [], NOW))
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["companies"][0]["source"] == {"when": "2026-12-01"}


def test_feed_only_new_and_escaped(tmp_path):
    jobs = [
        rec(1, is_new=True, title="R&D <Thermal> Engineer \x0b", company="A&B \"Semi\"",
            url="https://example.com/job?a=1&b=2"),
        rec(2, is_new=False),
        rec(3, is_new=True, posted=None, first_seen="2026-12-21"),
    ]
    p = tmp_path / "feed.xml"
    export.write_feed(p, jobs, NOW, site_url="https://user.github.io/semi-jobs/")
    text = p.read_text(encoding="utf-8")
    root = ET.fromstring(text.encode("utf-8"))      # well-formed
    assert root.tag == "rss" and root.get("version") == "2.0"
    channel = root.find("channel")
    assert channel.findtext("link") == "https://user.github.io/semi-jobs/"
    items = channel.findall("item")
    assert [i.findtext("guid") for i in items] == ["Acme:3", "A&B \"Semi\":1"]  # newest first
    first = items[1]
    assert first.findtext("title") == "R&D <Thermal> Engineer  - A&B \"Semi\""
    assert first.findtext("link") == "https://example.com/job?a=1&b=2"
    assert first.findtext("pubDate") == "Sun, 20 Dec 2026 00:00:00 GMT"
    assert items[0].findtext("pubDate") == "Mon, 21 Dec 2026 00:00:00 GMT"
    assert [c.text for c in first.findall("category")] == ["A"]
    assert "&amp;" in text and "<Thermal>" not in text


def test_feed_empty_is_valid():
    root = ET.fromstring(export.rss([], NOW, "https://x.example/").encode("utf-8"))
    assert root.find("channel").findall("item") == []


def test_default_site_url(monkeypatch):
    monkeypatch.delenv("SEMI_JOBS_SITE_URL", raising=False)
    monkeypatch.setattr(export.http_mod, "REPO_URL", "https://github.com/SomeUser/semi-jobs")
    assert export.default_site_url() == "https://someuser.github.io/semi-jobs/"
    monkeypatch.setenv("SEMI_JOBS_SITE_URL", "https://jobs.example.org")
    assert export.default_site_url() == "https://jobs.example.org/"


def test_write_all(tmp_path):
    status = export.build_status([], [], NOW)
    paths = export.write_all(tmp_path / "data", jobs=[rec(1, is_new=True)], closed=[],
                             status=status, now=NOW, site_url="https://x.example/")
    assert sorted(p.name for p in paths.values()) == ["closed.json", "feed.xml", "jobs.json",
                                                      "status.json"]
    assert all(p.exists() for p in paths.values())
    assert not list((tmp_path / "data").glob("*.tmp"))
