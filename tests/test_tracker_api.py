"""apptracker/api.py and apptracker/__main__.py: the local server (TRACKER_SPEC 4, 5, 8, 12 API).

Only tmp_path, generated sample JDs/CVs and a fake JD fetch; never the network,
a real CV or the real data folder. The tracker's home (settings + index) is
passed explicitly as tmp_path / "home".
"""
from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import logging
import os
import re
import socket
import subprocess
import sys
import zipfile
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from apptracker import api, cvtext  # noqa: E402
from apptracker import settings as st  # noqa: E402
from apptracker import storage  # noqa: E402
from apptracker.__main__ import bind_port, main, parse_args  # noqa: E402
from apptracker.api import SITE_DIR, create_app, inject_config  # noqa: E402
from scraper import jd  # noqa: E402

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

PORT = 8766
BASE = f"http://127.0.0.1:{PORT}"
TOKEN = "test-token-" + "k" * 40
MB = 1024 * 1024
REPO = storage.REPO_ROOT

JOBS = [
    {"id": "Micron:JR108640", "company": "Micron", "title": "Semiconductor Process Engineer - Photo",
     "location": "Boise, ID", "url": "https://micron.wd1.myworkdayjobs.com/External/job/JR108640",
     "posted": "2026-12-15", "category": "chipmakers", "tags": ["A"], "type": "Full-time"},
    {"id": "Micron:JR200001", "company": "Micron", "title": "Thermal Engineer - Advanced Packaging",
     "location": "Boise, ID", "url": "https://micron.wd1.myworkdayjobs.com/External/job/JR200001",
     "posted": "2026-12-16", "category": "chipmakers", "tags": ["B"], "type": "Full-time"},
    {"id": "Lightmatter:4001", "company": "Lightmatter", "title": "Packaging Engineer",
     "location": "Boston, MA", "url": "https://job-boards.greenhouse.io/lightmatter/jobs/4001",
     "posted": "2026-12-10", "category": "startups", "tags": ["B"], "type": "Full-time"},
    {"id": "KLA:R5", "company": "KLA", "title": "Metrology Intern",
     "location": "Milpitas, CA", "url": "https://kla.wd1.myworkdayjobs.com/Search/job/R5",
     "posted": "2026-12-01", "category": "equipment_eda", "tags": ["A"], "type": "Intern"},
]
CLOSED = [
    {"id": "Etched:9", "company": "Etched", "title": "Thermal Engineer", "location": "CA",
     "url": "https://jobs.ashbyhq.com/etched/9", "closed_on": "2026-12-18"},
]

SAMPLE_JD = ("## Thermal Engineer - Advanced Packaging\n\n"
             "- Run CFD simulations with Ansys Fluent and COMSOL.\n"
             "- Characterize warpage with SEM and FIB cross-sections.\n")
JD_HTML = "<h2>Thermal Engineer</h2><p>Run CFD <script>alert('x')</script></p>"
CV_LINES = ["Jane Q. Sample - Thermal engineer",
            "Skills: Ansys Fluent, COMSOL, CFD, warpage simulation",
            "Hobby: zymurgyexpert"]


# ---------------------------------------------------------------- sample files

def make_pdf(lines: list[str]) -> bytes:
    """A minimal valid one-page PDF with Helvetica text."""
    def esc(s):
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    ops = ["BT", "/F1 11 Tf", "14 TL", "72 720 Td"]
    for line in lines:
        ops += [f"({esc(line)}) Tj", "T*"]
    ops.append("ET")
    stream = "\n".join(ops).encode("latin-1")
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def make_docx(paragraphs: list[str], heading: str | None = None) -> bytes:
    docx = pytest.importorskip("docx")
    doc = docx.Document()
    if heading:
        doc.add_heading(heading, level=1)
    for p in paragraphs:
        doc.add_paragraph(p)
    doc.add_paragraph("A bullet point", style="List Bullet")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


CV_PDF = make_pdf(CV_LINES)


# ---------------------------------------------------------------- fixtures

class Clock:
    def __init__(self, start=datetime(2026, 12, 22, 9, 0, 0)):
        self.t = start

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


class FakeJD:
    """Stands in for jd.fetch_description; never touches the network."""

    def __init__(self):
        self.calls: list[str] = []
        self.results: dict[str, object] = {}

    def __call__(self, job):
        self.calls.append(job.get("id"))
        res = self.results.get(job.get("id"),
                               {"html": JD_HTML, "markdown": SAMPLE_JD, "source": "workday"})
        if isinstance(res, BaseException):
            raise res
        return res


class Env:
    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.home = tmp_path / "home"
        self.data = tmp_path / "Tài liệu" / "JobApplications"   # non-ASCII, like the real one
        self.jobs_dir = tmp_path / "jobs"
        self.home.mkdir()
        self.jobs_dir.mkdir()
        self.write_jobs(JOBS, CLOSED)
        self.write_settings()

    def write_jobs(self, jobs, closed=None):
        (self.jobs_dir / "jobs.json").write_text(json.dumps({"jobs": jobs}), encoding="utf-8")
        if closed is not None:
            (self.jobs_dir / "closed.json").write_text(json.dumps({"jobs": closed}),
                                                       encoding="utf-8")

    def write_settings(self, **extra):
        data = {"data_folder": str(self.data), "jobs_data_dir": str(self.jobs_dir), **extra}
        (self.home / st.SETTINGS_FILE).write_text(json.dumps(data), encoding="utf-8")

    def folders(self):
        apps = self.data / "applications"
        return sorted(p for p in apps.iterdir() if p.is_dir()) if apps.is_dir() else []

    def all_files(self):
        return sorted(str(p.relative_to(self.data)) for p in self.data.rglob("*") if p.is_file())


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def fake_jd():
    return FakeJD()


@pytest.fixture
def opened():
    return []


@pytest.fixture
def quits():
    return []


@pytest.fixture
def make_client(env, clock, fake_jd, opened, quits):
    stack = ExitStack()

    def make(*, token_header=True, **kw):
        options = dict(port=PORT, token=TOKEN, home=env.home, clock=clock, jd_fetch=fake_jd,
                       cv_extract=cvtext.extract_text, opener=opened.append, report_delay=0,
                       on_quit=lambda: quits.append(True))
        options.update(kw)
        app = create_app(**options)
        headers = {"X-Tracker-Token": TOKEN} if token_header else {}
        client = stack.enter_context(TestClient(app, base_url=BASE, headers=headers))
        client.app_obj = app
        return client

    yield make
    stack.close()


@pytest.fixture
def client(make_client):
    return make_client()


@pytest.fixture
def anon(client):
    """A client for the same (started) app without the token header."""
    return TestClient(client.app_obj, base_url=BASE)


def create(client, job_id="Micron:JR108640", **body):
    r = client.post("/api/applications", json={"job_id": job_id, **body})
    assert r.status_code == 201, r.text
    return r.json()


def upload(client, app_id, name="CV_v3_packaging.pdf", data=CV_PDF, kind="cv", expect=201):
    r = client.post(f"/api/applications/{app_id}/files",
                    files={"file": (name, data, "application/octet-stream")}, data={"kind": kind})
    assert r.status_code == expect, r.text
    return r.json()


def folder_of(env, app_id):
    for f in env.folders():
        rec = json.loads((f / "application.json").read_text(encoding="utf-8"))
        if rec["id"] == app_id:
            return f
    raise AssertionError("no folder")


# ---------------------------------------------------------------- Host / Origin / token

BAD_HOSTS = ["evil.example", "evil.example:8766", "127.0.0.1", "localhost", "127.0.0.1:9999",
             "localhost:8766.evil.example", "127.0.0.1:8766@evil.example", "[::1]:8766",
             "0.0.0.0:8766", "127.0.0.2:8766"]


@pytest.mark.parametrize("host", BAD_HOSTS)
def test_bad_host_is_rejected_everywhere(client, host, quits):
    for method, path in [("GET", "/"), ("GET", "/index.html"), ("GET", "/app.js"),
                         ("GET", "/data/jobs.json"), ("GET", "/api/applications"),
                         ("POST", "/api/backup"), ("POST", "/api/quit")]:
        r = client.request(method, path, headers={"Host": host})
        assert r.status_code == 403, (method, path)
        assert r.json()["code"] == "bad_host"
        assert TOKEN not in r.text
    assert quits == []


def test_localhost_and_ip_hosts_are_accepted(client):
    for host in (f"127.0.0.1:{PORT}", f"localhost:{PORT}", f"LOCALHOST:{PORT}"):
        assert client.get("/api/applications", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("origin", ["http://evil.example", "null", f"http://127.0.0.1:{PORT + 1}",
                                    f"https://127.0.0.1:{PORT}", f"http://localhost:{PORT}.evil",
                                    f"http://127.0.0.1:{PORT}/", "file://"])
def test_foreign_origin_is_rejected_on_changes(client, env, origin, quits):
    r = client.post("/api/applications", json={"job_id": "Micron:JR108640"},
                    headers={"Origin": origin})
    assert r.status_code == 403 and r.json()["code"] == "bad_origin"
    for method, path in [("POST", "/api/quit"), ("PUT", "/api/settings"),
                         ("DELETE", "/api/applications/0000aaaa"), ("PATCH", "/api/applications/x"),
                         ("OPTIONS", "/api/applications")]:
        assert client.request(method, path, headers={"Origin": origin}).status_code == 403
    assert env.folders() == [] and quits == []


def test_same_origin_requests_are_accepted(client):
    r = client.post("/api/applications", json={"job_id": "Micron:JR108640"},
                    headers={"Origin": BASE})
    assert r.status_code == 201
    r = client.post("/api/applications", json={"job_id": "KLA:R5"},
                    headers={"Origin": f"http://localhost:{PORT}", "Host": f"localhost:{PORT}"})
    assert r.status_code == 201


TOKEN_ROUTES = [("GET", "/api/applications"), ("GET", "/api/applications/0000aaaa"),
                ("GET", "/api/applications/0000aaaa/files/cv.pdf"), ("GET", "/api/search?q=x"),
                ("GET", "/api/attention"), ("GET", "/api/cvs"), ("GET", "/api/settings"),
                ("GET", "/api/setup-state"), ("GET", "/api/export/csv"),
                ("POST", "/api/applications"), ("POST", "/api/quit"), ("POST", "/api/backup"),
                ("PUT", "/api/settings"), ("DELETE", "/api/applications/0000aaaa"),
                ("POST", "/"), ("PUT", "/app.js"), ("GET", "/api/nope")]


@pytest.mark.parametrize("headers", [{}, {"X-Tracker-Token": ""}, {"X-Tracker-Token": "wrong"},
                                     {"X-Tracker-Token": TOKEN + "x"},
                                     {"X-Tracker-Token": TOKEN.upper()},
                                     {"Authorization": f"Bearer {TOKEN}"},
                                     {"Cookie": f"X-Tracker-Token={TOKEN}"}])
def test_missing_or_wrong_token_is_rejected(anon, env, headers, quits):
    for method, path in TOKEN_ROUTES:
        r = anon.request(method, path, headers=headers)
        assert r.status_code == 403, (method, path)
        assert r.json()["code"] == "bad_token"
    assert env.folders() == [] and quits == []


def test_token_in_the_url_is_not_accepted(anon):
    for q in (f"?token={TOKEN}", f"?X-Tracker-Token={TOKEN}", f"?x-tracker-token={TOKEN}"):
        assert anon.get("/api/applications" + q).status_code == 403


def test_public_files_need_no_token(anon, env):
    assert anon.get("/").status_code == 200
    assert anon.get("/app.js").status_code == 200
    assert anon.get("/style.css").status_code == 200
    r = anon.get("/data/jobs.json")
    assert r.status_code == 200 and r.content == (env.jobs_dir / "jobs.json").read_bytes()


def test_security_headers(client):
    r = client.get("/api/applications")
    assert r.headers["cache-control"] == "no-store"
    assert "sandbox" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cross-origin-resource-policy"] == "same-origin"
    r = client.get("/app.js")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-type"].startswith("text/javascript")
    r = client.get("/")
    assert r.headers["cache-control"] == "no-store"
    csp = r.headers["content-security-policy"]
    script_src = csp.split("script-src")[1].split(";")[0]
    assert "frame-ancestors 'none'" in csp and "'unsafe-inline'" not in script_src


def test_no_api_docs_or_external_assets(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


# ---------------------------------------------------------------- the page

def test_index_gets_the_config_only_from_the_local_server(client):
    disk = (SITE_DIR / "index.html").read_text(encoding="utf-8")
    assert "window.TRACKER" not in disk                 # the public site never has it
    r = client.get("/")
    page = r.text
    assert page.count("window.TRACKER") == 1
    m = re.search(r'<script nonce="([^"]+)">window\.TRACKER = (\{.*?\});</script>\n', page)
    assert m, page[:2000]
    assert json.loads(m.group(2)) == {"token": TOKEN, "apiBase": "/api"}
    assert m.start() < page.index('src="app.js"')        # before app.js
    assert f"'nonce-{m.group(1)}'" in r.headers["content-security-policy"]
    assert page.replace(m.group(0), "") == disk           # nothing else changed
    assert client.get("/index.html").text.count("window.TRACKER") == 1
    again = client.get("/").headers["content-security-policy"]
    assert re.search(r"nonce-([^']+)", again).group(1) != m.group(1)
    for name in ("app.js", "style.css"):
        assert client.get(f"/{name}").content == (SITE_DIR / name).read_bytes()


def test_inject_config_escapes_and_falls_back():
    out = inject_config("<html><head></head><body></body></html>", "</script><b>&", "n1")
    assert "</script><b>" not in out.split("window.TRACKER")[1].split(";</script>")[0]
    assert out.index("window.TRACKER") < out.index("</head>")
    cfg = re.search(r"window\.TRACKER = (\{.*?\});", out).group(1)
    assert json.loads(cfg)["token"] == "</script><b>&"
    assert inject_config("plain", "tok", "n").startswith('<script nonce="n">')


@pytest.mark.parametrize("path", ["/..%2Fapptracker%2Fapi.py", "/%2e%2e/README.md", "/README.md",
                                  "/data/seen.json", "/data/..%2F..%2Fstate%2Fseen.json",
                                  "/data/%2E%2E", "/apptracker/api.py", "/site/app.js",
                                  "/.git/config", "/data/feed.xml.bak", "/app.js%00.png",
                                  "/..%5C..%5Capptracker%5Capi.py", "/requirements.txt",
                                  "/tests/conftest.py"])
def test_static_routes_serve_only_site_files(client, path):
    assert client.get(path).status_code == 404, path


def test_data_files_come_from_the_jobs_dir_read_only(client, env):
    r = client.get("/data/closed.json")
    assert r.status_code == 200 and json.loads(r.content) == {"jobs": CLOSED}
    assert client.get("/data/status.json").status_code == 404      # not in the tmp jobs dir


# ---------------------------------------------------------------- create, status, upload, search

def test_create_status_upload_search_flow(client, env, fake_jd):
    out = create(client)
    app = out["application"]
    assert out["jd"]["ok"] is True and out["jd"]["source"] == "workday"
    assert out["jd"]["markdown"] == SAMPLE_JD and out["jd"]["text"] == SAMPLE_JD
    assert "html" not in out["jd"]                       # untrusted HTML never sent to the page
    assert app["status"] == "Saved" and app["jd"]["missing"] is False
    assert fake_jd.calls == ["Micron:JR108640"]
    folder = folder_of(env, app["id"])
    assert (folder / "job_description.md").read_text(encoding="utf-8") == SAMPLE_JD
    assert (folder / "job_description.html").read_text(encoding="utf-8") == JD_HTML

    detail = client.get(f"/api/applications/{app['id']}").json()
    assert detail["jd_markdown"] == SAMPLE_JD and detail["jd_html_saved"] is True
    assert "<script" not in json.dumps(detail)

    edited = SAMPLE_JD + "\nNice to have: hybrid bonding and zirconia lapping.\n"
    r = client.post(f"/api/applications/{app['id']}/status",
                    json={"status": "Applied", "jd": {"markdown": edited},
                          "fields": {"date_applied": "2026-12-21", "notes": "Referral from Ana",
                                     "follow_up": "2027-01-05"}})
    assert r.status_code == 200, r.text
    app = r.json()["application"]
    assert [h["status"] for h in app["status_history"]] == ["Saved", "Applied"]
    assert app["date_applied"] == "2026-12-21" and app["notes"] == "Referral from Ana"
    assert app["jd"]["edited"] is True and app["jd"]["fetched_from"] == "workday"
    assert app["jd_markdown"] == edited

    res = upload(client, app["id"])
    assert res["file"]["kind"] == "cv" and res["duplicate"] is None
    assert res["file"]["sha256"] == res["sha256"] and len(res["sha256"]) == 64
    assert res["cv_text"] == {"indexed": True, "note": ""}
    assert not {"match", "in_cv", "missing"} & set(res)       # no JD-CV keyword match
    assert (folder / res["file"]["file"]).read_bytes() == CV_PDF
    assert res["application"]["cv"]["name"] == "CV_v3_packaging.pdf"

    other = create(client, "Lightmatter:4001")["application"]
    dup = upload(client, other["id"])["duplicate"]
    assert dup["count"] == 1
    assert dup["message"] == "Same CV as used for 1 other application (CV_v3_packaging.pdf)"
    assert dup["uses"][0]["app_id"] == app["id"]

    hits = client.get("/api/search", params={"q": "zirconia lapp"}).json()["results"]
    assert [h["id"] for h in hits] == [app["id"]]
    assert hits[0]["company"] == "Micron" and hits[0]["status"] == "Applied"
    assert any(p["match"] for s in hits[0]["snippets"] for p in s["parts"])
    # CV text is stored in the index (spec 5.2) but not searchable from the page:
    # searching CVs is T6, to be asked about first.
    for params in ({"q": "zymurgyexpert"}, {"q": "zymurgyexpert", "include_cv": "true"},
                   {"q": "zymurgyexpert", "include_cv": "1"}):
        assert client.get("/api/search", params=params).json()["results"] == []
    index = client.app_obj.state.tracker.index
    stored = index.search("zymurgyexpert", include_cv=True)
    assert {h["id"] for h in stored} == {app["id"], other["id"]}

    listing = client.get("/api/applications").json()
    assert listing["counts"] == {"Applied": 1, "Saved": 1}
    assert listing["applications"][0]["id"] == app["id"]       # newest applied first
    assert listing["jobs_loaded"] is True


def test_duplicate_create_is_409_with_the_existing_id(client):
    app_id = create(client)["application"]["id"]
    r = client.post("/api/applications", json={"job_id": "Micron:JR108640"})
    assert r.status_code == 409 and r.json()["app_id"] == app_id


def test_create_validation(client, env):
    cases = [{"job_id": "Nope:1"}, {"job_id": ""}, {"job_id": "Micron:JR108640", "status": "Hired"},
             {"job_id": "Micron:JR108640", "fields": {"follow_up": "tomorrow"}},
             {"job_id": "Micron:JR108640", "surprise": 1},
             {"job_id": "Micron:JR108640", "jd": {"markdown": "   "}},
             {"job_id": "Micron:JR108640", "jd": {"markdown": "a", "text": "b"}}]
    for body in cases:
        r = client.post("/api/applications", json=body)
        assert r.status_code in (400, 404), body
    assert env.folders() == []
    assert client.post("/api/applications", content=b"{not json",
                       headers={"content-type": "application/json"}).status_code == 400
    assert client.post("/api/applications", json=[1, 2]).status_code == 400
    big = b'{"job_id": "' + b"x" * (9 * MB) + b'"}'
    assert client.post("/api/applications", content=big).status_code == 413


def test_create_with_a_job_from_the_published_site(client, env):
    job = {"id": "Wolfspeed:R9", "company": "Wolfspeed", "title": "SiC Epitaxy Engineer",
           "url": "https://cree.wd1.myworkdayjobs.com/x/job/R9"}
    out = create(client, "Wolfspeed:R9", job=job, fetch_jd=False)
    assert out["application"]["job_snapshot"]["company"] == "Wolfspeed" and out["jd"] is None
    bad = dict(job, id="Wolfspeed:R10", url="javascript:alert(1)")
    r = client.post("/api/applications", json={"job_id": "Wolfspeed:R10", "job": bad})
    assert r.status_code == 400


# ---------------------------------------------------------------- JD fetch paths and JD text

def test_saved_with_jd_unavailable_creates_record_and_asks_to_paste(client, env, fake_jd):
    fake_jd.results["Micron:JR108640"] = jd.JDUnavailable("Micron is a manual company; paste it",
                                                          "manual")
    out = create(client)
    assert out["jd"] == {"ok": False, "paste": True, "reason": "Micron is a manual company; paste it",
                         "platform": "manual"}
    app = out["application"]
    assert app["jd"]["missing"] is True and app["status"] == "Saved"
    assert not (folder_of(env, app["id"]) / "job_description.md").exists()

    pasted = "Pasted JD: <b>CMP</b> & [slurry](javascript:alert(1)) *wafers*"
    r = client.put(f"/api/applications/{app['id']}/jd", json={"text": pasted})
    app = r.json()["application"]
    assert app["jd"]["missing"] is False and app["jd"]["fetched_from"] == "pasted"
    assert app["jd_text"].strip() == pasted               # plain text round-trips
    assert not jd.unsafe_markdown(app["jd_markdown"])     # the saved file is safe Markdown


@pytest.mark.parametrize("md", ["Hi <img src=x onerror=alert(1)> there",
                                "[click](javascript:alert(1))", "![pic](https://e.example/x.png)",
                                "<script>alert(1)</script>", "[ref]: https://e.example"])
def test_unsafe_markdown_from_the_page_is_stored_as_escaped_text(client, env, md):
    app_id = create(client)["application"]["id"]
    app = client.put(f"/api/applications/{app_id}/jd", json={"markdown": md}).json()["application"]
    saved = (folder_of(env, app_id) / "job_description.md").read_text(encoding="utf-8")
    assert not jd.unsafe_markdown(saved) and saved == app["jd_markdown"]
    assert app["jd"]["edited"] is True and md.split("(")[0].strip("!<") in app["jd_text"]


def test_safe_markdown_edit_is_kept_as_markdown(client, env):
    app_id = create(client)["application"]["id"]
    md = "## Role\n\n- **CMP** and [our site](https://micron.com/x)\n"
    app = client.put(f"/api/applications/{app_id}/jd", json={"markdown": md}).json()["application"]
    assert app["jd_markdown"] == md


@pytest.mark.parametrize("exc", [RuntimeError("boom"), KeyError("x"), ValueError("bad"),
                                 jd.JDFetchError("HTTP 500", "workday"), TimeoutError()])
def test_unexpected_jd_errors_never_fail_saved(client, fake_jd, exc):
    fake_jd.results["Micron:JR108640"] = exc
    out = create(client)
    assert out["jd"]["ok"] is False and out["jd"]["paste"] is True
    assert out["application"]["jd"]["missing"] is True


@pytest.mark.parametrize("result", [None, {}, {"markdown": "   "}, "text", {"markdown": 5}])
def test_odd_jd_results_become_paste(client, fake_jd, result):
    fake_jd.results["Micron:JR108640"] = result
    assert create(client)["jd"]["paste"] is True


def test_fetch_jd_on_demand_and_for_manual_records(client, fake_jd):
    fake_jd.results["Micron:JR108640"] = jd.JDFetchError("timeout", "workday")
    app_id = create(client)["application"]["id"]
    del fake_jd.results["Micron:JR108640"]
    r = client.post(f"/api/applications/{app_id}/jd/fetch")
    assert r.json()["jd"]["ok"] is True and r.json()["application"]["jd"]["missing"] is False
    manual = client.post("/api/applications/manual",
                         json={"company": "Amkor", "title": "Packaging Engineer"}).json()
    r = client.post(f"/api/applications/{manual['application']['id']}/jd/fetch", json={})
    assert r.json()["jd"]["paste"] is True and "manual" in r.json()["jd"]["reason"]


def test_preview_then_create_applied_keeps_source_and_html(client, env, fake_jd):
    r = client.post("/api/jd/preview", json={"job_id": "Micron:JR200001"})
    assert r.json()["ok"] is True and "html" not in r.json()
    assert env.folders() == []                          # a preview creates nothing
    out = create(client, "Micron:JR200001", status="Applied", jd={"markdown": SAMPLE_JD},
                 fields={"date_applied": "2026-12-20"})
    app = out["application"]
    assert app["status"] == "Applied" and app["date_applied"] == "2026-12-20"
    assert [h["status"] for h in app["status_history"]] == ["Applied"]
    assert app["jd"]["fetched_from"] == "workday" and app["jd"]["edited"] is False
    assert (folder_of(env, app["id"]) / "job_description.html").read_text(encoding="utf-8") == JD_HTML
    assert fake_jd.calls == ["Micron:JR200001"]          # fetched once, by the preview


def test_status_with_interview_time_and_validation(client):
    app_id = create(client)["application"]["id"]
    url = f"/api/applications/{app_id}/status"
    assert client.post(url, json={"status": "Applied",
                                  "interview_at": "2026-12-30T10:00"}).status_code == 400
    assert client.post(url, json={"status": "Interview", "interview_at": "soon"}).status_code == 400
    assert client.post(url, json={"status": "Nope"}).status_code == 400
    r = client.post(url, json={"status": "Interview", "interview_at": "2026-12-30T10:00"})
    assert r.json()["application"]["status_history"][-1]["interview_at"] == "2026-12-30T10:00"


# ---------------------------------------------------------------- uploads: limits and types

def test_upload_over_20mb_is_rejected_by_content_length(client, env):
    app_id = create(client, fetch_jd=False)["application"]["id"]
    before = env.all_files()
    big = b"%PDF-1.4\n" + b"0" * (storage.MAX_UPLOAD_BYTES + 2 * MB)
    r = client.post(f"/api/applications/{app_id}/files", files={"file": ("cv.pdf", big)})
    assert r.status_code == 413
    assert env.all_files() == before


def test_upload_just_over_20mb_is_rejected_by_the_file_check(client, env):
    app_id = create(client, fetch_jd=False)["application"]["id"]
    before = env.all_files()
    data = b"%PDF-1.4\n" + b"0" * (storage.MAX_UPLOAD_BYTES - 9 + 1)
    assert len(data) == storage.MAX_UPLOAD_BYTES + 1
    r = client.post(f"/api/applications/{app_id}/files", files={"file": ("cv.pdf", data)},
                    data={"kind": "other"})
    assert r.status_code == 413
    assert env.all_files() == before
    upload(client, app_id, "big.pdf", data[:-1], kind="other")      # exactly 20 MB is fine


def _asgi_post(app, path, chunks, headers):
    """Drive the ASGI app directly with a streamed body (no Content-Length)."""
    consumed = 0
    sent = []

    async def receive():
        nonlocal consumed
        if consumed < len(chunks):
            consumed += 1
            return {"type": "http.request", "body": chunks[consumed - 1],
                    "more_body": consumed < len(chunks)}
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
             "scheme": "http", "path": path, "raw_path": path.encode(), "query_string": b"",
             "root_path": "", "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", PORT),
             "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]}
    asyncio.run(app(scope, receive, send))
    status = next(m["status"] for m in sent if m["type"] == "http.response.start")
    return status, consumed


def test_upload_limit_is_enforced_while_streaming(client, env):
    app_id = create(client, fetch_jd=False)["application"]["id"]
    before = env.all_files()
    head = (b"--BOUND\r\nContent-Disposition: form-data; name=\"file\"; filename=\"cv.pdf\"\r\n"
            b"Content-Type: application/pdf\r\n\r\n%PDF-1.4\n")
    chunks = [head] + [b"0" * MB] * 40                    # 40 MB, never read in full
    headers = {"host": f"127.0.0.1:{PORT}", "x-tracker-token": TOKEN,
               "content-type": "multipart/form-data; boundary=BOUND"}
    status, consumed = _asgi_post(client.app_obj, f"/api/applications/{app_id}/files", chunks,
                                  headers)
    assert status == 413
    assert consumed <= 23                                 # stopped at the cap, not at 40 MB
    assert env.all_files() == before
    status, consumed = _asgi_post(client.app_obj, "/api/cv/check", chunks, headers)
    assert status == 413 and consumed <= 23


DOCX_MAGIC = b"PK\x03\x04" + b"\x00" * 60
BAD_UPLOADS = [("cv.pdf", DOCX_MAGIC), ("cv.docx", b"%PDF-1.4\n%%EOF"), ("cv.doc", DOCX_MAGIC),
               ("cv.txt", b"MZ\x90\x00\x03\x00\x00\x00"), ("cv.md", b"%PDF-1.7\n"),
               ("cv.exe", b"MZ\x90\x00"), ("cv.html", b"<html><script>alert(1)</script>"),
               ("cv.svg", b"<svg onload=alert(1)>"), ("cv", b"%PDF-1.4\n"), ("cv.pdf", b""),
               ("cv.pdf.exe", b"%PDF-1.4\n"), ("cv.rtf", b"%PDF-1.4"), ("cv.odt", b"{\\rtf1}")]


@pytest.mark.parametrize("name,data", BAD_UPLOADS)
def test_upload_with_wrong_type_or_bytes_is_rejected(client, env, name, data):
    app_id = create(client, fetch_jd=False)["application"]["id"]
    before = env.all_files()
    r = client.post(f"/api/applications/{app_id}/files", files={"file": (name, data)})
    assert r.status_code == 415, r.text
    r = client.post("/api/cv/check", files={"file": (name, data)}, data={"app_id": app_id})
    assert r.status_code == 415
    assert env.all_files() == before
    assert client.get(f"/api/applications/{app_id}").json()["files"] == []


def test_upload_needs_exactly_one_file_and_a_known_kind(client):
    app_id = create(client, fetch_jd=False)["application"]["id"]
    url = f"/api/applications/{app_id}/files"
    assert client.post(url, data={"kind": "cv"}).status_code in (400, 415)
    assert client.post(url, files={"other": ("cv.pdf", CV_PDF)}).status_code == 400
    assert client.post(url, files={"file": ("cv.pdf", CV_PDF)},
                       data={"kind": "exe"}).status_code == 400
    assert client.post(url, content=b"raw",
                       headers={"content-type": "application/pdf"}).status_code == 415
    assert client.post("/api/applications/0000aaaa/files",
                       files={"file": ("cv.pdf", CV_PDF)}).status_code == 404


def test_unreadable_cv_gives_a_note_and_still_saves(client):
    app_id = create(client)["application"]["id"]
    res = upload(client, app_id, "old cv.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 100)
    assert res["cv_text"]["indexed"] is False
    note = res["cv_text"]["note"]
    assert ".doc" in note and note.endswith(api.NOT_SEARCHABLE) and "keyword" not in note
    assert res["application"]["files"][0]["original_name"] == "old cv.doc"


def test_slow_cv_extraction_gives_a_note_and_still_saves(make_client):
    c = make_client(cv_extract=lambda p: (None, "reading the CV took longer than 20 s - "
                                                "its text is not searchable"))
    app_id = create(c)["application"]["id"]
    res = upload(c, app_id)
    assert "took longer" in res["cv_text"]["note"] and res["file"]["kind"] == "cv"
    assert res["cv_text"]["indexed"] is False and len(res["application"]["files"]) == 1


def test_a_crashing_cv_reader_never_fails_the_save(make_client):
    def boom(path):
        raise RuntimeError("reader crashed")
    c = make_client(cv_extract=boom)
    app_id = create(c)["application"]["id"]
    res = upload(c, app_id)
    assert res["cv_text"]["indexed"] is False and "RuntimeError" in res["cv_text"]["note"]
    assert len(res["application"]["files"]) == 1


def test_server_reads_cvs_with_the_timeout_helper(monkeypatch, tmp_path):
    calls = []

    def fake(path, seconds=20.0):
        calls.append((Path(path).name, seconds))
        return "text", ""
    monkeypatch.setattr(cvtext, "extract_text_with_timeout", fake)
    assert api.extract_cv_text(tmp_path / "cv.pdf") == ("text", "")
    assert calls == [("cv.pdf", api.CV_TIMEOUT_S)]

    monkeypatch.setattr(cvtext, "extract_text_with_timeout",
                        lambda path, seconds=20.0: (None, "can't read .doc - keyword match skipped"))
    assert api.extract_cv_text(tmp_path / "cv.doc") == (
        None, f"can't read .doc - {api.NOT_SEARCHABLE}")

    def boom(path, seconds=20.0):
        raise RuntimeError("no processes")
    monkeypatch.setattr(cvtext, "extract_text_with_timeout", boom)
    text, note = api.extract_cv_text(tmp_path / "cv.pdf")
    assert text is None and "RuntimeError" in note and note.endswith(api.NOT_SEARCHABLE)


def test_default_cv_reader_runs_in_a_separate_process(make_client):
    c = make_client(cv_extract=None)                     # the real extract_text_with_timeout
    app_id = create(c)["application"]["id"]
    res = upload(c, app_id)
    assert res["cv_text"] == {"indexed": True, "note": ""}, res["cv_text"]
    stored = c.app_obj.state.tracker.index.search("zymurgyexpert", include_cv=True)
    assert [h["id"] for h in stored] == [app_id]


def test_cover_letter_text_is_not_read(client):
    app_id = create(client)["application"]["id"]
    res = upload(client, app_id, "cover.txt", b"Dear team", kind="cover_letter")
    assert res["cv_text"] is None and res["file"]["file"].startswith("cover letter - ")


def test_there_is_no_keyword_match(client, monkeypatch):
    """Dropped 2026-12-22 (TRACKER_SPEC 5.2): no endpoint, no in_cv/missing fields."""
    if hasattr(cvtext, "keyword_match"):
        def refuse(*a, **k):
            raise AssertionError("keyword_match must not be called")
        monkeypatch.setattr(cvtext, "keyword_match", refuse)
    app_id = create(client)["application"]["id"]
    res = upload(client, app_id)
    bodies = [res, client.get(f"/api/applications/{app_id}").json(),
              client.post("/api/cv/check", files={"file": ("CV.pdf", CV_PDF)}).json()]
    for body in bodies:
        text = json.dumps(body)
        assert '"in_cv"' not in text and '"missing": [' not in text and '"match"' not in text
    for path in ("/api/cv/analyze", "/api/cv/match", "/api/keywords",
                 f"/api/applications/{app_id}/match"):
        assert client.post(path, files={"file": ("CV.pdf", CV_PDF)}).status_code in (404, 405)


def test_cv_check_reports_duplicates_and_saves_nothing(client, env):
    app_id = create(client)["application"]["id"]
    upload(client, app_id)
    before = env.all_files()
    r = client.post("/api/cv/check", files={"file": ("CV.pdf", CV_PDF)})
    body = r.json()
    assert r.status_code == 200 and body["duplicate"]["count"] == 1
    assert body["sha256"] == hashlib.sha256(CV_PDF).hexdigest() and body["size"] == len(CV_PDF)
    assert "Same CV as used for 1 other application" in body["duplicate"]["message"]
    r = client.post("/api/cv/check", files={"file": ("CV.pdf", CV_PDF)}, data={"app_id": app_id})
    assert r.json()["duplicate"] is None                  # its own use doesn't count
    r = client.post("/api/cv/check", files={"file": ("new.txt", b"another CV")})
    assert r.json()["duplicate"] is None
    assert client.post("/api/cv/check", files={"file": ("CV.pdf", CV_PDF)},
                       data={"jd_text": "x"}).status_code == 400
    assert client.post("/api/cv/check", files={"file": ("CV.pdf", CV_PDF)},
                       data={"app_id": "0000aaaa"}).status_code == 404
    assert env.all_files() == before


# ---------------------------------------------------------------- serving files

# A bare ".." is not listed: HTTP clients (and browsers) remove dot segments
# before sending, so it never reaches the server; "%2E%2E" is the form that does.
TRAVERSAL_NAMES = ["..%2F..%2Fsettings.json", "..%5C..%5Capplication.json", "%2E%2E",
                   "application.json", "job_description.html", "job_description.md",
                   "C:%5CWindows%5Cwin.ini", "cv%20-%20missing.pdf", "%00", "cv%00.pdf",
                   "..%5C..%5C..%5Chome%5Csettings.json"]


@pytest.mark.parametrize("name", TRAVERSAL_NAMES)
def test_file_routes_serve_only_listed_files(client, env, opened, name):
    app_id = create(client)["application"]["id"]
    upload(client, app_id)
    before = env.all_files()
    for method, suffix in [("GET", ""), ("GET", "/preview"), ("POST", "/open"), ("DELETE", "")]:
        r = client.request(method, f"/api/applications/{app_id}/files/{name}{suffix}")
        assert r.status_code in (404, 405), (method, suffix, r.status_code)
        assert b"<script" not in r.content and b"status_history" not in r.content
    assert opened == [] and env.all_files() == before


@pytest.mark.parametrize("app_id", ["..%2F..", "..%5C..%5Chome", "%2E%2E", "0000aaaa", "x" * 70])
def test_unknown_or_hostile_app_ids_are_404(client, app_id, opened):
    for method, path in [("GET", ""), ("PATCH", ""), ("DELETE", ""), ("POST", "/open-folder"),
                         ("GET", "/files/cv.pdf")]:
        r = client.request(method, f"/api/applications/{app_id}{path}",
                           **({"json": {}} if method == "PATCH" else {}))
        assert r.status_code in (404, 405), (method, path)
    assert opened == []


def test_pdf_is_served_inline_everything_else_as_attachment(client):
    app_id = create(client)["application"]["id"]
    pdf = upload(client, app_id)["file"]["file"]
    txt = upload(client, app_id, "notes.txt", b"<html><script>alert(1)</script></html>",
                 kind="other")["file"]["file"]
    r = client.get(f"/api/applications/{app_id}/files/{pdf}")
    assert r.status_code == 200 and r.content == CV_PDF
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith("inline")
    assert "CV_v3_packaging.pdf" in r.headers["content-disposition"]
    r2 = client.get(f"/api/applications/{app_id}/files/{txt}")
    assert r2.headers["content-type"] == "application/octet-stream"
    assert r2.headers["content-disposition"].startswith("attachment")
    for resp in (r, r2):
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert "sandbox" in resp.headers["content-security-policy"]
        assert resp.headers["cache-control"] == "no-store"
        assert "html" not in resp.headers["content-type"]


def test_docx_preview_is_plain_text_blocks(client):
    pytest.importorskip("mammoth")
    app_id = create(client)["application"]["id"]
    data = make_docx(["Process engineer, <script>alert(1)</script> & CMP"], heading="Jane Sample")
    name = upload(client, app_id, "CV v4.docx", data)["file"]["file"]
    r = client.get(f"/api/applications/{app_id}/files/{name}/preview")
    body = r.json()
    assert r.headers["content-type"].startswith("application/json")
    assert body["available"] is True and body["kind"] == "docx"
    assert {"type": "heading", "level": 1, "text": "Jane Sample"} in body["blocks"]
    assert {"type": "paragraph", "text": "Process engineer, <script>alert(1)</script> & CMP"} \
        in body["blocks"]
    assert any(b["type"] == "list_item" for b in body["blocks"])
    pdf = upload(client, app_id)["file"]["file"]
    assert client.get(f"/api/applications/{app_id}/files/{pdf}/preview").json()["available"] is False
    md = upload(client, app_id, "cv.md", b"# CV\n\nLine one\n\nLine two", kind="other")["file"]["file"]
    blocks = client.get(f"/api/applications/{app_id}/files/{md}/preview").json()["blocks"]
    assert [b["text"] for b in blocks] == ["# CV", "Line one", "Line two"]


def test_html_blocks_drop_markup():
    blocks, truncated = api.html_blocks(
        "<h2>Title</h2><p>a &lt;b&gt; <img src=x onerror=alert(1)>b<br>c</p>"
        "<script>evil()</script><ul><li><p>item</p></li></ul><table><tr><td>cell</td></tr></table>")
    assert blocks == [{"type": "heading", "level": 2, "text": "Title"},
                      {"type": "paragraph", "text": "a <b> b\nc"},
                      {"type": "paragraph", "text": "item"}, {"type": "cell", "text": "cell"}]
    assert truncated is False


def test_remove_file_moves_it_to_trash(client, env):
    app_id = create(client)["application"]["id"]
    name = upload(client, app_id)["file"]["file"]
    r = client.delete(f"/api/applications/{app_id}/files/{name}")
    assert r.status_code == 200 and r.json()["application"]["files"] == []
    assert not (folder_of(env, app_id) / name).exists()
    assert any(p.name == name for p in (env.data / "trash").rglob("*") if p.is_file())


def test_file_in_use_is_409(client, monkeypatch):
    app_id = create(client)["application"]["id"]
    name = upload(client, app_id)["file"]["file"]

    def busy(self, *a, **kw):
        raise storage.FileInUse()
    monkeypatch.setattr(storage.Store, "delete", busy)
    monkeypatch.setattr(storage.Store, "remove_file", busy)
    for r in (client.delete(f"/api/applications/{app_id}"),
              client.delete(f"/api/applications/{app_id}/files/{name}")):
        assert r.status_code == 409 and r.json()["code"] == "file_in_use"
        assert "close" in r.json()["error"]


def test_open_folder_and_file_only_inside_the_data_folder(client, env, opened):
    app_id = create(client)["application"]["id"]
    name = upload(client, app_id)["file"]["file"]
    assert client.post(f"/api/applications/{app_id}/open-folder").json() == {"ok": True}
    assert client.post(f"/api/applications/{app_id}/files/{name}/open").status_code == 200
    assert client.post("/api/open-data-folder").status_code == 200
    folder = folder_of(env, app_id).resolve()
    assert opened == [folder, folder / name, env.data.resolve()]
    for p in opened:
        assert p.resolve().is_relative_to(env.data.resolve())


def test_open_failure_is_reported(make_client):
    def boom(path):
        raise OSError("no app for this file type")
    c = make_client(opener=boom)
    app_id = create(c)["application"]["id"]
    r = c.post(f"/api/applications/{app_id}/open-folder")
    assert r.status_code == 500 and "no app" in r.json()["error"]


# ---------------------------------------------------------------- manual, patch, delete

def test_manual_add(client, env):
    r = client.post("/api/applications/manual", json={
        "company": "Amkor", "title": "Packaging Engineer", "url": "https://amkor.com/careers/1",
        "location": "Tempe, AZ", "jd": {"text": "Flip chip and wafer bumping."},
        "fields": {"date_applied": "2026-12-19", "contact": "recruiter@example.com"}})
    assert r.status_code == 201, r.text
    app = r.json()["application"]
    assert app["source"] == "manual" and app["job_id"] is None and app["status"] == "Applied"
    assert app["date_applied"] == "2026-12-19" and app["contact"] == "recruiter@example.com"
    assert app["jd"]["fetched_from"] == "pasted" and app["jd_text"].startswith("Flip chip")
    upload(client, app["id"])
    hits = client.get("/api/search", params={"q": "bumping"}).json()["results"]
    assert [h["id"] for h in hits] == [app["id"]]
    for bad in ({"company": "A", "title": "B", "url": "javascript:alert(1)"},
                {"company": "A", "title": "B", "url": "ftp://x.example/a"},
                {"company": "", "title": "B"}, {"company": "A"},
                {"company": "A", "title": "B", "status": "Hired"},
                {"company": "A", "title": "B", "jd_markdown": "x"}):
        assert client.post("/api/applications/manual", json=bad).status_code == 400
    assert len(env.folders()) == 1


def test_patch_fields_and_snapshot(client):
    app_id = create(client)["application"]["id"]
    url = f"/api/applications/{app_id}"
    r = client.patch(url, json={"notes": "Called back", "follow_up": "2027-01-02",
                                "job_snapshot": {"title": "Process Engineer - Photo (II)"}})
    app = r.json()["application"]
    assert app["notes"] == "Called back" and app["follow_up"] == "2027-01-02"
    assert app["job_snapshot"]["title"] == "Process Engineer - Photo (II)"
    assert app["job_snapshot"]["company"] == "Micron"
    for bad in ({"follow_up": "01/02/2027"}, {"status": "Offer"}, {"job_snapshot": "x"},
                {"job_snapshot": {"url": "javascript:alert(1)"}}, {"job_snapshot": {"title": ""}},
                {"job_snapshot": {"evil": 1}}, {"notes": 5}):
        assert client.patch(url, json=bad).status_code == 400, bad


def test_unsafe_link_edited_on_disk_is_not_returned(client, env):
    app_id = create(client)["application"]["id"]
    path = folder_of(env, app_id) / "application.json"
    rec = json.loads(path.read_text(encoding="utf-8"))
    rec["job_snapshot"]["url"] = "javascript:alert(document.domain)"
    path.write_text(json.dumps(rec), encoding="utf-8")
    assert client.get(f"/api/applications/{app_id}").json()["job_snapshot"]["url"] is None
    listed = client.get("/api/applications").json()["applications"][0]
    assert listed["job_snapshot"]["url"] is None


def test_delete_moves_the_folder_to_trash(client, env):
    app_id = create(client)["application"]["id"]
    upload(client, app_id)
    name = folder_of(env, app_id).name
    r = client.delete(f"/api/applications/{app_id}")
    assert r.status_code == 200 and r.json()["trashed_to"].startswith(name[:20])
    trashed = env.data / "trash" / r.json()["trashed_to"]
    assert (trashed / "application.json").is_file()
    assert any(p.name.startswith("cv - ") for p in trashed.iterdir())
    assert client.get(f"/api/applications/{app_id}").status_code == 404
    assert client.get("/api/search", params={"q": "COMSOL"}).json()["results"] == []
    assert client.get("/api/applications").json()["applications"] == []


# ---------------------------------------------------------------- closed postings, reposts

def test_posting_closed_is_shown_persisted_and_linking_keeps_history(client, env):
    app_id = create(client)["application"]["id"]
    upload(client, app_id)
    env.write_jobs([j for j in JOBS if j["id"] != "Micron:JR108640"])
    listed = client.get("/api/applications").json()["applications"][0]
    assert listed["posting_closed"] is True and listed["posting_closed_on"] == "2026-12-22"
    on_disk = json.loads((folder_of(env, app_id) / "application.json").read_text(encoding="utf-8"))
    assert on_disk["posting_closed_on"] == "2026-12-22" and len(on_disk["files"]) == 1
    assert listed["repost"] == []
    items = client.get("/api/attention").json()["items"]
    assert [i["kind"] for i in items] == ["saved_posting_closed"]

    repost = {**JOBS[0], "id": "Micron:JR999999",
              "title": "Semiconductor Process Engineer – Photo (JR999999)"}
    other = {**JOBS[0], "id": "Micron:JR999998", "title": "Semiconductor Process Engineer - Etch"}
    env.write_jobs([j for j in JOBS if j["id"] != "Micron:JR108640"] + [repost, other])
    listed = client.get("/api/applications").json()["applications"][0]
    assert [c["job_id"] for c in listed["repost"]] == ["Micron:JR999999"]
    assert listed["job_id"] == "Micron:JR108640"           # never linked automatically

    assert client.post(f"/api/applications/{app_id}/link-job",
                       json={"job_id": "Etched:9"}).status_code == 404    # closed job
    r = client.post(f"/api/applications/{app_id}/link-job", json={"job_id": "Micron:JR999999"})
    app = r.json()["application"]
    assert app["job_id"] == "Micron:JR999999" and app["posting_closed"] is False
    assert app["job_links"][0]["from"] == "Micron:JR108640"
    assert [h["status"] for h in app["status_history"]] == ["Saved"]
    assert len(app["files"]) == 1


def test_failed_job_list_never_marks_records_closed(client, env):
    app_id = create(client)["application"]["id"]
    (env.jobs_dir / "jobs.json").write_text("{broken", encoding="utf-8")
    listed = client.get("/api/applications").json()
    assert listed["jobs_loaded"] is False
    assert listed["applications"][0]["posting_closed"] is False
    assert json.loads((folder_of(env, app_id) / "application.json")
                      .read_text(encoding="utf-8"))["posting_closed_on"] is None


# ---------------------------------------------------------------- needs attention

def test_attention_stale_snooze_no_response_and_interviews(client, clock):
    app_id = create(client, status="Applied")["application"]["id"]
    clock.advance(days=22)
    items = client.get("/api/attention").json()["items"]
    assert [(i["kind"], i["id"]) for i in items] == [("stale", app_id)]
    assert items[0]["actions"] == ["mark_no_response", "snooze"]
    client.post(f"/api/applications/{app_id}/snooze")
    assert client.get("/api/attention").json()["items"] == []
    clock.advance(days=7)
    assert [i["kind"] for i in client.get("/api/attention").json()["items"]] == ["stale"]
    client.post(f"/api/applications/{app_id}/status", json={"status": "No response"})
    assert client.get("/api/attention").json()["items"] == []
    assert client.post(f"/api/applications/{app_id}/snooze", json={"days": 0}).status_code == 400

    other = create(client, "KLA:R5")["application"]["id"]
    when = (clock() + timedelta(days=3)).strftime("%Y-%m-%dT10:00")
    client.post(f"/api/applications/{other}/status",
                json={"status": "Interview", "interview_at": when,
                      "fields": {"follow_up": clock().date().isoformat()}})
    kinds = [i["kind"] for i in client.get("/api/attention").json()["items"]]
    assert kinds == ["interview_soon", "follow_up_due"]


# ---------------------------------------------------------------- CVs, settings

def test_cvs_view_and_rename(client, env):
    a = create(client, status="Applied", fields={"date_applied": "2026-12-10"})["application"]["id"]
    b = create(client, "KLA:R5", status="Applied",
               fields={"date_applied": "2026-12-20"})["application"]["id"]
    sha = upload(client, a)["sha256"]
    upload(client, b)
    upload(client, b, "cover.txt", b"Dear team", kind="cover_letter")
    cvs = client.get("/api/cvs").json()["cvs"]
    assert len(cvs) == 1
    row = cvs[0]
    assert row["sha256"] == sha and row["count"] == 2 and row["name"] is None
    assert (row["first_used"], row["last_used"]) == ("2026-12-10", "2026-12-20")
    assert row["display_name"] == "CV_v3_packaging.pdf"
    r = client.put(f"/api/cvs/{sha}/name", json={"name": "CV v3 – packaging"})
    assert r.json() == {"sha256": sha, "name": "CV v3 – packaging"}
    assert client.get("/api/cvs").json()["cvs"][0]["display_name"] == "CV v3 – packaging"
    c = create(client, "Lightmatter:4001")["application"]["id"]
    dup = upload(client, c)["duplicate"]
    assert dup["message"] == "Same CV as used for 2 other applications (CV v3 – packaging)"
    saved = json.loads((env.home / st.SETTINGS_FILE).read_text(encoding="utf-8"))
    assert saved["cv_names"] == {sha: "CV v3 – packaging"}
    assert client.put("/api/cvs/nothex/name", json={"name": "x"}).status_code == 400
    assert client.put(f"/api/cvs/{sha}/name", json={"name": "x" * 101}).status_code == 400


def test_first_run_setup(make_client, env):
    (env.home / st.SETTINGS_FILE).unlink()
    env.data.parent.mkdir()           # like Documents: the parent exists, JobApplications not yet
    c = make_client()
    state = c.get("/api/setup-state").json()
    assert state["configured"] is False and state["needs_setup"] is True
    assert state["data_folder"] == str(st.default_data_folder())
    r = c.get("/api/applications")
    assert r.status_code == 409 and r.json()["code"] == "setup_required"
    assert c.post("/api/backup").status_code == 409
    r = c.post("/api/settings", json={"data_folder": str(env.data),
                                      "jobs_data_dir": str(env.jobs_dir)})
    assert r.status_code == 200, r.text
    assert r.json()["configured"] is True and r.json()["jobs_loaded"] is True
    assert (env.data / "applications").is_dir() and (env.data / "report.html").is_file()
    saved = json.loads((env.home / st.SETTINGS_FILE).read_text(encoding="utf-8"))
    assert Path(saved["data_folder"]) == env.data.resolve()
    state = c.get("/api/setup-state").json()
    assert state["configured"] is True and Path(state["data_folder"]) == env.data.resolve()
    create(c)


def test_settings_refuse_bad_data_folders(client, env, tmp_path):
    before = (env.home / st.SETTINGS_FILE).read_text(encoding="utf-8")
    for folder in (str(REPO / "JobApplications"), str(REPO / "site" / "data"), "relative/path",
                   str(tmp_path / "no" / "such" / "parent" / "JobApplications"), "",
                   str(tmp_path / ("x" * 140))):
        r = client.put("/api/settings", json={"data_folder": folder})
        assert r.status_code == 400, folder
    assert not (REPO / "JobApplications").exists()
    assert not (tmp_path / "no").exists()
    assert (env.home / st.SETTINGS_FILE).read_text(encoding="utf-8") == before
    for bad in ({"stale_days": "21"}, {"stale_days": 0}, {"statuses": []}, {"statuses": ["Saved"]},
                {"pages_url": "http://insecure.example/"}, {"pages_url": 5}, {"token": "x"}):
        assert client.put("/api/settings", json=bad).status_code == 400, bad


def test_settings_update_and_move_data_folder(client, env, tmp_path):
    r = client.put("/api/settings", json={"stale_days": 10})
    assert r.status_code == 200 and r.json()["settings"]["stale_days"] == 10
    create(client)
    new = tmp_path / "Elsewhere" / "JobApplications"
    new.parent.mkdir()
    r = client.put("/api/settings", json={"data_folder": str(new)})
    assert r.status_code == 200 and r.json()["settings"]["data_folder"] == str(new.resolve())
    assert client.get("/api/applications").json()["applications"] == []   # the new folder is empty
    saved = json.loads((env.home / st.SETTINGS_FILE).read_text(encoding="utf-8"))
    assert saved["stale_days"] == 10 and Path(saved["data_folder"]) == new.resolve()


def test_data_folder_override_is_not_saved(make_client, env, tmp_path):
    other = tmp_path / "Override" / "JobApplications"
    before = (env.home / st.SETTINGS_FILE).read_text(encoding="utf-8")
    c = make_client(data_folder=str(other))
    view = c.get("/api/settings").json()
    assert view["data_folder_override"] is True
    assert view["settings"]["data_folder"] == str(other)
    create(c)
    assert (other / "applications").is_dir() and not env.data.exists()
    assert (env.home / st.SETTINGS_FILE).read_text(encoding="utf-8") == before


# ---------------------------------------------------------------- marks, backup, exports

def test_marks_import_plan_and_apply(client, env, fake_jd):
    tracked = create(client)["application"]["id"]
    calls_before = list(fake_jd.calls)
    marks = {"version": 1, "exported_at": "2026-12-22T10:00:00Z", "marks": {
        "Micron:JR108640": {"saved": True, "applied": False},
        "Micron:JR200001": {"saved": True, "applied": "2026-12-01"},
        "KLA:R5": {"saved": True},
        "Etched:9": {"saved": "2026-12-17"},
        "Gone:404": {"saved": True},
        "Lightmatter:4001": {"saved": False, "applied": False}}}
    plan = client.post("/api/marks/plan", json=marks).json()
    assert [(c["job_id"], c["status"], c["date"]) for c in plan["create"]] == [
        ("Etched:9", "Saved", "2026-12-17"), ("KLA:R5", "Saved", None),
        ("Micron:JR200001", "Applied", "2026-12-01")]
    assert [s["job_id"] for s in plan["skip"]] == ["Micron:JR108640"]
    assert plan["skip"][0]["app_id"] == tracked
    assert plan["unknown"] == ["Gone:404"] and len(env.folders()) == 1

    res = client.post("/api/marks/import", json=marks).json()
    assert sorted(c["job_id"] for c in res["created"]) == ["Etched:9", "KLA:R5", "Micron:JR200001"]
    assert res["unknown"] == ["Gone:404"]
    assert fake_jd.calls == calls_before                    # never a bulk JD fetch
    apps = {a["job_id"]: a for a in client.get("/api/applications").json()["applications"]}
    assert apps["Micron:JR200001"]["status"] == "Applied"
    assert apps["Micron:JR200001"]["date_applied"] == "2026-12-01"
    again = client.post("/api/marks/import", json=marks).json()
    assert again["created"] == [] and len(again["skipped"]) == 4
    assert len(env.folders()) == 4
    for bad in ({"version": 2, "marks": {}}, {"marks": []}, {"version": 1, "marks": {"a": 5}}):
        assert client.post("/api/marks/import", json=bad).status_code == 400


def test_backup_zip_and_rotation(client, env, clock):
    app_id = create(client)["application"]["id"]
    cv = upload(client, app_id)["file"]["file"]
    folder = folder_of(env, app_id).name
    names = []
    for _ in range(12):
        clock.advance(seconds=1)
        r = client.post("/api/backup")
        assert r.status_code == 200
        names.append(r.json()["file"])
    zips = sorted(p.name for p in (env.data / "backups").iterdir())
    assert zips == sorted(names[-10:]) and all(n.endswith(".tracker-backup.zip") for n in zips)
    with zipfile.ZipFile(env.data / "backups" / names[-1]) as z:
        listed = set(z.namelist())
    assert f"applications/{folder}/application.json" in listed
    assert f"applications/{folder}/{cv}" in listed and "report.html" in listed
    assert not any(n.startswith("backups/") or "/.tmp-" in n for n in listed)


def check_internal_error(r, *secrets_):
    assert r.status_code == 500
    assert r.headers["content-type"] == "application/json"
    body = r.json()
    assert body["code"] == "internal" and set(body) == {"error", "code"}
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in r.headers["content-security-policy"]
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-frame-options"] == "DENY"
    for secret in secrets_:
        assert secret not in r.text
    assert "Traceback" not in r.text


def test_unexpected_os_error_is_a_json_500_with_security_headers(client, env, caplog):
    (env.data / "calendar.ics").mkdir()                  # the export can't replace a folder
    with caplog.at_level(logging.ERROR, logger="apptracker.api"):
        r = client.post("/api/export/ics")
    check_internal_error(r, str(env.data), "calendar.ics", "Tài liệu", "WinError", "Errno")
    assert "could not be read or written" in r.json()["error"]
    assert any(rec.exc_info and issubclass(rec.exc_info[0], OSError) for rec in caplog.records)
    assert client.get("/api/applications").status_code == 200     # the server keeps going


def test_unexpected_error_never_shows_its_text(client, env, monkeypatch, caplog):
    def boom(*a, **k):
        raise RuntimeError(f"secret detail {env.data}")
    monkeypatch.setattr(client.app_obj.state.tracker, "attention_view", boom)
    monkeypatch.setattr(client.app_obj.state.tracker, "jobs_dir", boom)
    with caplog.at_level(logging.ERROR, logger="apptracker.api"):
        r = client.get("/api/attention")
        check_internal_error(r, "secret detail", str(env.data))
        r = client.get("/data/jobs.json")                 # outside /api/ too
    assert r.status_code == 500 and r.json()["code"] == "internal"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "secret detail" in caplog.text                  # but it is logged


@pytest.mark.skipif(sys.platform != "win32", reason="directory junctions are Windows-only")
def test_backup_skips_directory_junctions(client, env, tmp_path):
    app_id = create(client)["application"]["id"]
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("not part of the data folder", encoding="utf-8")
    links = [folder_of(env, app_id) / "loop", env.data / "elsewhere"]
    targets = [env.data, outside]                         # back up the tree / out of it
    try:
        for link, target in zip(links, targets):
            done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                  capture_output=True, timeout=30)
            if done.returncode != 0 or not link.exists():
                pytest.skip("could not create a directory junction here")
        assert not links[0].is_symlink() and api.is_link(links[0])
        r = client.post("/api/backup")
        assert r.status_code == 200, r.text
        with zipfile.ZipFile(env.data / "backups" / r.json()["file"]) as z:
            listed = z.namelist()
        assert not any("/loop/" in n or n.startswith("elsewhere/") or n.endswith("secret.txt")
                       for n in listed), listed
        assert any(n.endswith("/application.json") for n in listed)
        assert len(listed) < 20
    finally:
        for link in links:
            if os.path.lexists(link):
                os.rmdir(link)                            # removes the junction, not its target
    assert (outside / "secret.txt").is_file() and (env.data / "applications").is_dir()


def test_is_link(tmp_path):
    (tmp_path / "d").mkdir()
    (tmp_path / "f.txt").write_text("x", encoding="utf-8")
    assert api.is_link(tmp_path / "d") is False and api.is_link(tmp_path / "f.txt") is False
    assert api.is_link(tmp_path / "missing") is False


def test_csv_export(client):
    app_id = create(client)["application"]["id"]
    client.patch(f"/api/applications/{app_id}",
                 json={"notes": '=HYPERLINK("http://evil.example","x")', "contact": "@me"})
    client.put(f"/api/applications/{app_id}/jd", json={"text": "Uses <SEM> & [FIB]"})
    r = client.get("/api/export/csv")
    assert r.status_code == 200 and r.content.startswith(b"\xef\xbb\xbf")
    assert r.headers["content-type"].startswith("text/csv")
    assert r.headers["content-disposition"].startswith("attachment")
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
    header, row = rows[0], rows[1]
    assert "jd_text" not in header
    assert row[header.index("notes")] == "'" + '=HYPERLINK("http://evil.example","x")'
    assert row[header.index("contact")] == "'@me"
    assert row[header.index("company")] == "Micron"
    rows = list(csv.reader(io.StringIO(
        client.get("/api/export/csv", params={"include_jd": 1}).content.decode("utf-8-sig"))))
    assert rows[1][rows[0].index("jd_text")].strip() == "Uses <SEM> & [FIB]"   # plain text


def test_ics_export_writes_into_the_data_folder(client, env):
    app_id = create(client)["application"]["id"]
    client.post(f"/api/applications/{app_id}/status",
                json={"status": "Interview", "interview_at": "2026-12-30T10:00",
                      "fields": {"follow_up": "2027-01-04"}})
    body = client.post("/api/export/ics").json()
    path = Path(body["path"])
    assert path == env.data.resolve() / "calendar.ics" and body["events"] == 2
    text = path.read_text(encoding="utf-8")
    assert text.startswith("BEGIN:VCALENDAR") and "DTSTART:20261230T100000" in text


def test_rebuild_index_and_quit(client, quits):
    create(client)
    r = client.post("/api/index/rebuild")
    assert r.status_code == 200 and r.json()["counts"]["added"] == 1
    assert client.get("/api/search", params={"q": "comsol"}).json()["results"]
    r = client.post("/api/quit")
    assert r.status_code == 200 and quits == [True]


# ---------------------------------------------------------------- daily scrape safety

def _snapshot(roots):
    out = {}
    for root in roots:
        if root.is_dir():
            for p in root.rglob("*"):
                if p.is_file():
                    stat = p.stat()
                    out[str(p)] = (stat.st_size, stat.st_mtime_ns)
    return out


def test_nothing_is_written_under_site_state_or_the_main_checkout(make_client, env):
    main_root = storage.main_checkout_root()
    roots = [REPO / "site", REPO / "state", REPO / "config", main_root / "site",
             main_root / "state"]
    before = _snapshot(roots)
    repo_top = sorted(p.name for p in REPO.iterdir())
    env.write_settings(jobs_data_dir="")                 # read the real jobs.json, read-only
    c = make_client()
    jobs_file = main_root / "site" / "data" / "jobs.json"
    job_id = None
    if jobs_file.is_file():
        r = c.get("/data/jobs.json")
        assert r.status_code == 200 and r.content == jobs_file.read_bytes()
        job_id = json.loads(jobs_file.read_text(encoding="utf-8"))["jobs"][0]["id"]
    if job_id:
        app_id = create(c, job_id)["application"]["id"]
    else:
        app_id = c.post("/api/applications/manual",
                        json={"company": "A", "title": "B"}).json()["application"]["id"]
    c.post(f"/api/applications/{app_id}/status", json={"status": "Applied"})
    upload(c, app_id)
    c.post("/api/backup")
    c.post("/api/export/ics")
    c.get("/api/export/csv")
    c.get("/")
    c.get("/api/applications")
    c.put("/api/settings", json={"stale_days": 14})
    assert _snapshot(roots) == before
    assert sorted(p.name for p in REPO.iterdir()) == repo_top
    assert "report.html" in {p.name for p in env.data.iterdir()}


# ---------------------------------------------------------------- __main__

def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_bind_port_takes_the_next_free_port():
    start = _free_port()
    first, port1 = bind_port(start)
    try:
        assert port1 >= start and first.getsockname()[0] == "127.0.0.1"
        second, port2 = bind_port(port1)
        try:
            assert port2 > port1
        finally:
            second.close()
    finally:
        first.close()


def test_cli_arguments():
    args = parse_args(["--port", "9000", "--no-browser", "--data-folder", "D:/x"])
    assert (args.port, args.no_browser, args.data_folder) == (9000, True, "D:/x")
    assert parse_args([]).port == 8766 and parse_args([]).no_browser is False
    for bad in (["--port", "80"], ["--port", "70000"], ["--port", "x"], ["--nope"]):
        with pytest.raises(SystemExit):
            parse_args(bad)


def test_cli_refuses_a_data_folder_inside_the_repo(capsys):
    assert main(["--no-browser", "--data-folder", str(REPO / "JobApplications")]) == 2
    assert "inside" in capsys.readouterr().err
    assert not (REPO / "JobApplications").exists()


def test_create_app_needs_a_real_token(tmp_path):
    with pytest.raises(ValueError):
        create_app(port=PORT, token="short", home=tmp_path)
