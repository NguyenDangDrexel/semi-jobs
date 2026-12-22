"""report.html for the phone (TRACKER_SPEC 9.1): self-contained, inert, escaped.

Offline; everything is written under tmp_path.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from apptracker import report
from apptracker.report import Debouncer, build_html, generate, safe_url
from apptracker.storage import STATUSES, Store

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

GOOD_URL = "https://micron.wd1.myworkdayjobs.com/External/job/JR108640"
HOSTILE = '<script>alert(1)</script><img src=x onerror=alert(2)>"\'&'
NOW = datetime(2026, 12, 22, 9, 30)


def rec(app_id, status="Applied", *, company="Micron", title="Process Engineer", url=GOOD_URL,
        applied="2026-12-20", history_at="2026-12-20T10:00:00", **extra):
    return {"id": app_id, "job_id": f"Micron:{app_id}", "status": status,
            "status_history": [{"status": "Saved", "at": "2026-12-18T09:00:00"},
                               {"status": status, "at": history_at}],
            "date_applied": applied, "created_at": "2026-12-18T09:00:00",
            "job_snapshot": {"company": company, "title": title, "location": "Boise, ID",
                             "url": url},
            "files": [], **extra}


TAGS = {"html", "head", "meta", "title", "style", "body", "header", "h1", "h2", "h3", "p",
        "ul", "li", "a", "b", "section", "article", "span", "details", "summary", "div"}
ATTRS = {"lang", "charset", "name", "content", "http-equiv", "class", "id", "href", "rel",
         "aria-labelledby"}


def inert(page: str, allowed_links: set[str]) -> None:
    """The properties every report must have: only these tags and attributes
    (no script, img, iframe, link, form, svg, base, event handlers, src),
    no CSS that loads anything, links only to anchors or the postings."""
    for m in re.finditer(r"<([a-zA-Z][a-zA-Z0-9]*)([^>]*)>", page):
        name, attrs = m.group(1).lower(), re.sub(r'"[^"]*"', '""', m.group(2))
        assert name in TAGS, m.group(0)
        for attr in re.findall(r"([^\s=/]+)\s*=", attrs):
            assert attr.lower() in ATTRS, m.group(0)
        assert "'" not in attrs and "`" not in attrs, m.group(0)   # every value double-quoted
    assert len(re.findall(r"http-equiv=", page)) == 1
    assert '<meta http-equiv="Content-Security-Policy" content="default-src \'none\';' in page
    css = "".join(re.findall(r"<style>(.*?)</style>", page, re.S)).lower()
    assert "url(" not in css and "@import" not in css and "expression(" not in css
    for href in re.findall(r'href="([^"]*)"', page):
        assert href.startswith("#") or href in allowed_links, href


# ---------------------------------------------------------------- build_html

def test_everything_is_escaped_and_nothing_is_loaded():
    r = rec("a1", company=HOSTILE, title=HOSTILE, url=GOOD_URL)
    r["job_snapshot"]["location"] = HOSTILE
    items = [{"kind": "stale", "id": "a1", "company": HOSTILE, "title": "t",
              "message": HOSTILE}]
    page, _ = build_html([r], jd_texts={"a1": "Intro\n" + HOSTILE + "\n<style>*{}</style>"},
                         attention_items=items, statuses=STATUSES,
                         cv_names={}, generated=NOW)
    inert(page, {GOOD_URL})
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "&lt;img src=x onerror=alert(2)&gt;&quot;&#x27;&amp;" in page
    assert page.count("<style>") == 1                    # only the report's own CSS


@pytest.mark.parametrize("url", ["javascript:alert(1)", "JAVASCRIPT:alert(1)",
                                 "data:text/html,<script>alert(1)</script>",
                                 "vbscript:x", "//evil.example/x", "/relative",
                                 'https://x.example/"onmouseover="alert(1)',
                                 "https://x.example/a b", "ftp://x.example/", "", None, 42])
def test_only_http_links_become_links(url):
    page, _ = build_html([rec("a1", url=url)], jd_texts={}, attention_items=[],
                         statuses=STATUSES, generated=NOW)
    inert(page, set())
    assert "Open the posting" not in page
    assert safe_url(url) is None


def test_posting_link_does_not_leak_the_referrer():
    page, _ = build_html([rec("a1")], jd_texts={}, attention_items=[], statuses=STATUSES,
                         generated=NOW)
    inert(page, {GOOD_URL})
    assert f'<a href="{GOOD_URL}" rel="noopener noreferrer">Open the posting</a>' in page
    assert '<meta name="referrer" content="no-referrer">' in page


def test_attention_first_then_statuses_in_settings_order():
    recs = [rec("a1", "Interview"), rec("a2", "Applied"), rec("a3", "Applied"),
            rec("a4", "Saved", applied=None), rec("a5", "Old custom status")]
    items = [{"kind": "follow_up_due", "id": "a2", "company": "Micron", "title": "Process",
              "message": "Follow-up was due 2026-12-21"}]
    page, _ = build_html(recs, jd_texts={}, attention_items=items, statuses=STATUSES,
                         generated=NOW)
    heads = re.findall(r"<h2[^>]*>([^<]*)</h2>", page)
    assert heads == ["Needs attention (1)", "Saved (1)", "Applied (2)", "Interview (1)",
                     "Old custom status (1)"]
    assert '<a href="#app-a2">Micron · Process</a>: Follow-up was due 2026-12-21' in page
    assert 'id="app-a2"' in page
    assert "5 applications." in page


def test_empty_report():
    page, _ = build_html([], jd_texts={}, attention_items=[], statuses=STATUSES, generated=NOW)
    inert(page, set())
    assert "Nothing needs attention." in page and "No applications yet." in page


def test_jd_is_collapsible_plain_text_and_capped():
    long_jd = "x" * (report.MAX_JD_CHARS + 50)
    page, _ = build_html([rec("a1"), rec("a2"), rec("a3")],
                         jd_texts={"a1": "## Duties\n- **etch** & clean", "a2": long_jd,
                                   "a3": None},
                         attention_items=[], statuses=STATUSES, generated=NOW)
    assert ('<details><summary>Job description</summary><div class="jd">'
            "## Duties\n- **etch** &amp; clean</div></details>") in page
    assert "Job description (shortened)" in page and "x" * (report.MAX_JD_CHARS + 1) not in page
    assert page.count("No job description saved.") == 1


def test_cv_name_shown_notes_and_contact_not():
    r = rec("a1", notes="private note 123", contact="recruiter@example.com",
            files=[{"kind": "cv", "file": "cv - CV.pdf", "original_name": "CV.pdf",
                    "sha256": "ab" * 32},
                   {"kind": "cover_letter", "file": "cover letter - c.txt",
                    "original_name": "c.txt", "sha256": "cd" * 32}])
    page, _ = build_html([r], jd_texts={}, attention_items=[], statuses=STATUSES,
                         cv_names={"ab" * 32: "CV v3 – packaging"}, generated=NOW)
    assert "CV: CV v3 – packaging" in page
    assert "private note" not in page and "recruiter@" not in page and "c.txt" not in page


def test_closed_posting_and_interview_shown():
    r = rec("a1", "Interview")
    r["status_history"][-1]["interview_at"] = "2026-12-28T14:00"
    page, _ = build_html([r], jd_texts={}, attention_items=[], statuses=STATUSES,
                         closed_states={"a1": {"closed_on": "2026-12-21"}}, generated=NOW)
    assert "Posting closed 2026-12-21" in page and "Interview 2026-12-28 14:00" in page


def test_hash_ignores_the_time_but_not_the_content():
    a, h1 = build_html([rec("a1")], jd_texts={}, attention_items=[], statuses=STATUSES,
                       generated=NOW)
    b, h2 = build_html([rec("a1")], jd_texts={}, attention_items=[], statuses=STATUSES,
                       generated=NOW + timedelta(hours=3))
    _, h3 = build_html([rec("a1", "Rejected")], jd_texts={}, attention_items=[],
                       statuses=STATUSES, generated=NOW)
    assert a != b and h1 == h2 and h1 != h3
    assert a.endswith(f"<!-- report-sha256: {h1} -->\n")


def test_control_characters_and_lone_surrogates_do_not_break_it():
    page, _ = build_html([rec("a1", company="Mi\x00cr\x1bon\ud800")], jd_texts={},
                         attention_items=[], statuses=STATUSES, generated=NOW)
    page.encode("utf-8")                                  # no lone surrogates left
    assert "\x00" not in page and "\x1b" not in page


# ---------------------------------------------------------------- generate()

class Clock:
    def __init__(self, start):
        self.now = start

    def __call__(self):
        return self.now


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "Tài liệu" / "JobApplications",
                 clock=Clock(datetime(2026, 11, 20, 9, 0)))


JOB = {"id": "Micron:JR108640", "company": "Micron", "title": "Process Engineer",
       "location": "Boise, ID", "url": GOOD_URL, "posted": "2026-11-18"}


def gen(store, **kw):
    options = dict(statuses=STATUSES, cv_names={}, stale_days=21, jobs_index=None,
                   closed_index=None, now=NOW)
    options.update(kw)
    return generate(store, **options)


def test_generate_writes_once_and_only_when_changed(store):
    app = store.create_from_job(JOB, status="Applied")
    res = gen(store)
    path = store.root / "report.html"
    assert res == {"path": path, "written": True}
    first = path.read_text(encoding="utf-8")
    inert(first, {GOOD_URL})
    assert [p.name for p in store.root.iterdir() if p.name.startswith(".tmp-")] == []

    assert gen(store, now=NOW + timedelta(minutes=5))["written"] is False   # time alone
    assert path.read_text(encoding="utf-8") == first

    store.set_status(app["id"], "Rejected")
    assert gen(store)["written"] is True
    assert "Rejected (1)" in path.read_text(encoding="utf-8")
    assert [p.name for p in store.root.iterdir() if p.name.startswith(".tmp-")] == []


def test_generate_never_includes_cv_contents(store):
    app = store.create_from_job(JOB, status="Applied")
    store.add_file(app["id"], b"Secret CV body ZQXJ-unique-cv-words", "My CV.txt", kind="cv")
    store.update(app["id"], notes="call back Tuesday", contact="ana@example.com")
    gen(store, cv_names={})
    page = (store.root / "report.html").read_text(encoding="utf-8")
    assert "CV: My CV.txt" in page
    assert "ZQXJ" not in page and "Tuesday" not in page and "ana@example.com" not in page


def test_generate_shows_saved_jd_markdown_as_plain_text(store):
    app = store.create_from_job(JOB, status="Saved")
    store.save_jd(app["id"], "Use \\<b> tags \\& \\_wafers\\_ \\[sic\\]\n<script>x</script>\n")
    gen(store)
    page = (store.root / "report.html").read_text(encoding="utf-8")
    inert(page, {GOOD_URL})
    assert "Use &lt;b&gt; tags &amp; _wafers_ [sic]" in page
    assert "\\&lt;" not in page and "\\_" not in page
    assert "&lt;script&gt;x&lt;/script&gt;" in page


def test_generate_lists_stale_applications_under_needs_attention(store):
    store.create_from_job(JOB, status="Applied")          # 2026-11-20, 32 days before NOW
    gen(store)
    page = (store.root / "report.html").read_text(encoding="utf-8")
    assert "Needs attention (1)" in page and "No reply yet" in page


def test_generate_marks_closed_postings_only_with_a_real_job_list(store):
    store.create_from_job(JOB, status="Saved")
    other = {"Micron:JR999": {"id": "Micron:JR999"}}
    gen(store, jobs_index=other, closed_index={})
    assert "Posting closed" in (store.root / "report.html").read_text(encoding="utf-8")
    gen(store, jobs_index={}, closed_index={})            # empty list proves nothing
    assert "Posting closed" not in (store.root / "report.html").read_text(encoding="utf-8")


def test_one_unreadable_jd_does_not_stop_the_report(store, monkeypatch):
    a = store.create_from_job(JOB, status="Applied")
    b = store.create_manual(company="Lab", title="Engineer", status="Applied")
    store.save_jd(b["id"], "Other JD text")

    real = store.read_jd

    def flaky(app_id):
        if app_id == a["id"]:
            raise OSError("locked by the sync client")
        return real(app_id)
    monkeypatch.setattr(store, "read_jd", flaky)
    assert gen(store)["written"] is True
    page = (store.root / "report.html").read_text(encoding="utf-8")
    assert "Other JD text" in page and page.count("No job description saved.") == 1


def test_report_file_is_readable_by_the_sync_client(store):
    store.create_manual(company="Lab", title="Engineer")
    path = gen(store)["path"]
    assert path.stat().st_mode & 0o444 == 0o444


# ---------------------------------------------------------------- Debouncer

def test_debouncer_without_delay_runs_right_away():
    calls = []
    d = Debouncer(lambda: calls.append(1), delay=0)
    d.schedule()
    d.schedule()
    assert calls == [1, 1]


def test_debouncer_coalesces_a_burst():
    calls = []
    done = threading.Event()

    def fn():
        calls.append(1)
        done.set()
    d = Debouncer(fn, delay=0.05)
    for _ in range(5):
        d.schedule()
    assert done.wait(5)
    time.sleep(0.2)
    assert calls == [1]


def test_debouncer_flush_and_cancel():
    calls = []
    d = Debouncer(lambda: calls.append(1), delay=60)
    d.schedule()
    d.schedule()
    assert calls == []
    d.flush()
    assert calls == [1]
    d.flush()                                             # nothing pending
    assert calls == [1]
    d.schedule()
    d.cancel()
    d.flush()
    assert calls == [1]


def test_debouncer_logs_errors_and_keeps_working(caplog):
    calls = []

    def fn():
        calls.append(1)
        if len(calls) == 1:
            raise OSError("disk full")
    d = Debouncer(fn, delay=0)
    with caplog.at_level(logging.ERROR, logger="apptracker.report"):
        d.schedule()                                      # does not raise
    assert "report.html could not be written" in caplog.text
    d.schedule()
    assert calls == [1, 1]


# ---------------------------------------------------------------- through the server

PORT = 8766
TOKEN = "report-test-token-" + "r" * 30


def offline(job):
    from scraper.jd import JDUnavailable
    raise JDUnavailable("offline in tests")


@pytest.fixture
def server(tmp_path):
    fastapi = pytest.importorskip("fastapi")              # noqa: F841
    from fastapi.testclient import TestClient

    from apptracker import settings as st
    from apptracker.api import create_app

    home, jobs_dir = tmp_path / "home", tmp_path / "jobs"
    data = tmp_path / "data" / "JobApplications"
    home.mkdir()
    jobs_dir.mkdir()
    (jobs_dir / "jobs.json").write_text(json.dumps({"jobs": [JOB]}), encoding="utf-8")
    (home / st.SETTINGS_FILE).write_text(json.dumps({"data_folder": str(data),
                                                     "jobs_data_dir": str(jobs_dir)}),
                                         encoding="utf-8")
    app = create_app(port=PORT, token=TOKEN, home=home, clock=lambda: NOW, report_delay=0,
                     jd_fetch=offline,
                     cv_extract=lambda p: ("cv text", ""), opener=lambda p: None)
    with TestClient(app, base_url=f"http://127.0.0.1:{PORT}",
                    headers={"X-Tracker-Token": TOKEN}) as client:
        yield client, data / "report.html"


def test_server_writes_the_report_on_startup_and_after_changes(server):
    client, path = server
    assert path.is_file() and "No applications yet." in path.read_text(encoding="utf-8")

    r = client.post("/api/applications", json={"job_id": JOB["id"], "fetch_jd": False})
    assert r.status_code == 201, r.text
    app_id = r.json()["application"]["id"]
    assert "Saved (1)" in path.read_text(encoding="utf-8")

    r = client.post(f"/api/applications/{app_id}/status",
                    json={"status": "Applied", "jd": {"text": "Pasted <b>JD</b> text"}})
    assert r.status_code == 200, r.text
    page = path.read_text(encoding="utf-8")
    inert(page, {GOOD_URL})
    assert "Applied (1)" in page and "Saved (1)" not in page
    assert "Pasted &lt;b&gt;JD&lt;/b&gt; text" in page

    client.delete(f"/api/applications/{app_id}")
    assert "No applications yet." in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("extra", ['<img src="x">', "<script>1</script>", '<a href="#x" onclick="y">',
                                   '<div style="background:url(x)">', "<a href='javascript:x'>",
                                   '<a href="https://evil.example/">', "<style>@import 'x';</style>",
                                   '<meta http-equiv="refresh" content="0;url=https://e.example">'])
def test_the_inert_check_itself_catches_active_content(extra):
    page, _ = build_html([], jd_texts={}, attention_items=[], statuses=STATUSES, generated=NOW)
    inert(page, set())
    with pytest.raises(AssertionError):
        inert(page.replace("</body>", extra + "</body>"), set())
