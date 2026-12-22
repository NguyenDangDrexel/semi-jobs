"""scraper/jd.py: one job's description per platform (TRACKER_SPEC.md 7, 12).

Fixtures are trimmed copies of real responses (2026-12-22): Analog Devices
(Workday), Lightmatter (Greenhouse), Fab2 (Ashby) and one public Lever posting
(no configured company uses Lever). No test touches the network.
"""
import html
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from scraper import jd
from scraper.http import HttpError
from scraper.sources import auto as auto_src
from scraper.sources import lever as lever_src

FIX = Path(__file__).parent / "fixtures"

ADI = {"name": "Analog Devices", "category": "chipmakers", "platform": "workday",
       "host": "analogdevices.wd1.myworkdayjobs.com", "tenant": "analogdevices", "site": "External"}
KLA = {"name": "KLA", "platform": "workday", "host": "kla.wd1.myworkdayjobs.com",
       "tenant": "kla", "site": ["Search", "UR"]}
LIGHTMATTER = {"name": "Lightmatter", "platform": "greenhouse", "slug": "lightmatter"}
FAB2 = {"name": "Fab2 (formerly Atomic Semi)", "platform": "ashby", "slug": "fab2"}
LEVERCO = {"name": "LeverCo", "platform": "lever", "slug": "leverco"}
COMPANIES = [ADI, KLA, LIGHTMATTER, FAB2, LEVERCO,
             {"name": "SR Co", "platform": "smartrecruiters", "slug": "srco"},
             {"name": "Hand Co", "platform": "manual", "careers_url": "https://example.com/jobs"},
             {"name": "Odd Co", "platform": "carrierpigeon"},
             {"name": "Auto Co", "platform": "auto", "slugs": ["autoco"]},
             {"name": "Custom Co", "platform": "custom", "adapter": "nosuchadapter"}]

ADI_JOB = {"id": "Analog Devices:R263497", "company": "Analog Devices",
           "title": "Semiconductor Packaging Engineer",
           "url": "https://analogdevices.wd1.myworkdayjobs.com/en-US/External/job/US-MA-Wilmington/"
                  "Semiconductor-Packaging-Engineer_R263497"}
GH_JOB = {"id": "Lightmatter:5378713008", "company": "Lightmatter",
          "url": "https://boards.greenhouse.io/lightmatter/jobs/5378713008?gh_jid=5378713008"}
LEVER_ID = "6ed76ce8-4156-4b60-b120-403538bd66cd"
LEVER_JOB = {"id": f"LeverCo:{LEVER_ID}", "company": "LeverCo",
             "url": f"https://jobs.lever.co/leverco/{LEVER_ID}"}
ASHBY_ID = "5d9f5890-424c-48e3-9ed1-91917b559ebe"
ASHBY_JOB = {"id": f"Fab2 (formerly Atomic Semi):{ASHBY_ID}", "company": "Fab2 (formerly Atomic Semi)",
             "url": f"https://jobs.ashbyhq.com/Fab2/{ASHBY_ID}"}

# An unescaped "<" outside code: the only way to get HTML (or an autolink).
LIVE_LT = re.compile(r"(?<!\\)<")


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


class FakeHttp:
    """Stands in for HttpClient: url -> JSON (or an exception to raise)."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def get_json(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if url not in self.responses:
            raise HttpError(f"HTTP 404 for {url}", 404, url)
        value = self.responses[url]
        if isinstance(value, Exception):
            raise value
        return value


def fetch(job, responses, companies=COMPANIES):
    http = FakeHttp(responses)
    return jd.fetch_description(job, http, companies=companies), http


@pytest.fixture(autouse=True)
def _no_lever_pacing(monkeypatch):
    monkeypatch.setattr(lever_src, "_pace", lambda: None)


@pytest.fixture(autouse=True)
def _convert_in_process(request, monkeypatch):
    """fetch_description converts in a child process (about 0.3 s each on
    Windows); most tests convert in-process instead. Tests that take the
    `real_child` fixture keep the child process."""
    if "real_child" not in request.fixturenames:
        monkeypatch.setattr(jd, "html_to_markdown_with_timeout",
                            lambda raw, seconds=None, *, platform=None, reader=None:
                            jd.html_to_markdown(raw))


@pytest.fixture
def real_child():
    """fetch_description really converts in a child process in this test."""
    yield
    import multiprocessing
    assert not [p for p in multiprocessing.active_children() if p.name == "jd-convert"]


# ---------------------------------------------------------------- Workday

WD_DETAIL = ("https://analogdevices.wd1.myworkdayjobs.com/wday/cxs/analogdevices/External"
             "/job/US-MA-Wilmington/Semiconductor-Packaging-Engineer_R263497")


def test_workday_detail_to_markdown():
    data = load("jd_workday_detail.json")
    out, http = fetch(ADI_JOB, {WD_DETAIL: data})
    assert [c[0] for c in http.calls] == [WD_DETAIL]
    assert http.calls[0][1]["headers"]["Accept"] == "application/json"
    assert out["source"] == "workday"
    assert out["html"] == data["jobPostingInfo"]["jobDescription"]
    md = out["markdown"]
    assert md.startswith("**About Analog Devices**\n\nAnalog Devices, Inc. (NASDAQ: [ADI]"
                         "(https://finance.yahoo.com/quote/ADI/?ltr=1)) is a global")
    assert "\n\n**Senior Systems Semiconductor Packaging Engineer**\n\n**About the Role**\n\n" in md
    assert ("\n- Engineering Analysis: - Perform detailed package analysis using 3D CAD tools "
            "such as SolidWorks and simulation tools such as ANSYS") in md
    assert md.count("\n- ") == 9
    assert "\u00a0" not in md and "\n\n\n" not in md
    assert md.endswith("across development phases\n")
    assert not LIVE_LT.search(md) and not jd.unsafe_markdown(md)


def test_workday_site_list_and_url_without_locale():
    job = {"id": "KLA:2041", "company": "KLA",
           "url": "https://kla.wd1.myworkdayjobs.com/UR/job/Milpitas-CA/Intern_2041"}
    url = "https://kla.wd1.myworkdayjobs.com/wday/cxs/kla/UR/job/Milpitas-CA/Intern_2041"
    out, http = fetch(job, {url: {"jobPostingInfo": {"jobDescription": "<p>Hi</p>"}}})
    assert http.calls[0][0] == url and out["markdown"] == "Hi\n"
    job["url"] = "https://kla.wd1.myworkdayjobs.com/en-US/search/job/Milpitas-CA/Intern_2041"
    url = "https://kla.wd1.myworkdayjobs.com/wday/cxs/kla/Search/job/Milpitas-CA/Intern_2041"
    out, http = fetch(job, {url: {"jobPostingInfo": {"jobDescription": "<p>Hi</p>"}}})
    assert http.calls[0][0] == url


@pytest.mark.parametrize("url", [
    "https://evil.example.com/en-US/External/job/X_1",                     # other host
    "https://analogdevices.wd1.myworkdayjobs.com/en-US/Other/job/X_1",     # unknown site
    "https://analogdevices.wd1.myworkdayjobs.com/en-US/External",          # no job path
    "https://analogdevices.wd1.myworkdayjobs.com/en-US/External/job/../../x/y",
    "https://analogdevices.wd1.myworkdayjobs.com/en-US/External/job/%2e%2e/y",
    "https://analogdevices.wd1.myworkdayjobs.com/en-US/External/job/a%2Fb",
    "https://analogdevices.wd1.myworkdayjobs.com/en-US/External/job//y",
    "http://analogdevices.wd1.myworkdayjobs.com/en-US/External/job/X_1",   # not https
    "https://[analogdevices/en-US/External/job/X_1",                       # urlsplit ValueError
    "",
])
def test_workday_bad_url_is_a_fetch_error_without_request(url):
    http = FakeHttp({})
    with pytest.raises(jd.JDFetchError):
        jd.fetch_description(dict(ADI_JOB, url=url), http, companies=COMPANIES)
    assert http.calls == []


def test_workday_unexpected_shape():
    with pytest.raises(jd.JDFetchError, match="jobPostingInfo"):
        fetch(ADI_JOB, {WD_DETAIL: {"errorCode": "x"}})
    with pytest.raises(jd.JDFetchError, match="empty"):
        fetch(ADI_JOB, {WD_DETAIL: {"jobPostingInfo": {"jobDescription": "<p> </p>"}}})


# ---------------------------------------------------------------- Greenhouse

GH_URL = "https://boards-api.greenhouse.io/v1/boards/lightmatter/jobs/5378713008"


def test_greenhouse_content_is_unescaped_then_converted():
    data = load("jd_greenhouse_job.json")
    assert "&lt;div" in data["content"]          # the feed escapes its HTML
    out, http = fetch(GH_JOB, {GH_URL: data})
    assert [c[0] for c in http.calls] == [GH_URL]
    assert out["source"] == "greenhouse"
    assert out["html"] == html.unescape(data["content"])
    md = out["markdown"]
    assert md.startswith("Lightmatter is leading the revolution in AI data center infrastructure")
    assert "Passage\u2122, capable of connecting" in md
    assert "\n\nIn this role, you will work on leading-edge packaging technologies" in md
    assert "thermo-mechanical analysis" in md
    assert "&lt;" not in md and not LIVE_LT.search(md) and not jd.unsafe_markdown(md)


def test_greenhouse_id_from_url_when_source_id_is_not_numeric():
    job = dict(GH_JOB, id="Lightmatter:abc")
    out, http = fetch(job, {GH_URL: load("jd_greenhouse_job.json")})
    assert http.calls[0][0] == GH_URL


# ---------------------------------------------------------------- Lever

def test_lever_posting_builds_description_lists_additional():
    data = load("jd_lever_posting.json")
    url = f"https://api.lever.co/v0/postings/leverco/{LEVER_ID}"
    out, http = fetch(LEVER_JOB, {url: data})
    assert [c[0] for c in http.calls] == [url]
    assert out["source"] == "lever"
    assert out["markdown"] == (
        "**A World-Changing Company**\n\n"
        "Palantir builds the world\u2019s leading software for data-driven decisions and "
        "operations. By bringing the right data to the people who need it, our platforms empower "
        "our partners to develop lifesaving drugs, forecast supply chain disruptions, locate "
        "missing children, and more.\n\n"
        "**The Role**\n\n"
        "### Administrative Business Partner (Foundry)\n\n"
        "- Provide administrative support to a portfolio of individuals/teams across the business.\n"
        "- Handle sophisticated calendars in a fast-paced environment, and prioritize commitments "
        "to enhance time and productivity.\n"
        "- Book travel arrangements (domestic and international).\n\n"
        "Palantir is particularly interested in applicants who have a current right to work in "
        "Singapore, and we encourage Singapore citizens to apply.\n")


def test_lever_plain_fallback_and_eu_region():
    data = load("jd_lever_posting.json")
    for key in ("description", "additional"):
        data.pop(key)
    data["lists"] = []
    company = dict(LEVERCO, region="eu")
    url = f"https://api.eu.lever.co/v0/postings/leverco/{LEVER_ID}"
    out, http = fetch(LEVER_JOB, {url: data}, companies=[company])
    assert http.calls[0][0] == url
    assert out["markdown"].startswith("A World-Changing Company")
    assert "Singapore citizens to apply." in out["markdown"]


RIGETTI_ID = "737e2452-a69a-4e87-81ac-eae4e5029dd2"


def test_lever_relevant_posting():
    """A real (trimmed) packaging posting from a public Lever board (Rigetti)."""
    company = {"name": "Rigetti", "platform": "lever", "slug": "rigetti"}
    job = {"id": f"Rigetti:{RIGETTI_ID}", "company": "Rigetti",
           "url": f"https://jobs.lever.co/rigetti/{RIGETTI_ID}"}
    url = f"https://api.lever.co/v0/postings/rigetti/{RIGETTI_ID}"
    out, http = fetch(job, {url: load("jd_lever_posting_rigetti.json")}, companies=[company])
    md = out["markdown"]
    assert http.calls[0][0] == url
    assert md.startswith("As a Packaging Engineer, you will be working in our cutting edge")
    assert "\n\n### Key Responsibilities\n\n- Take ownership of assembly and packaging" in md
    assert "\n\n### About You\n\n- At least 7+ years" in md
    assert "- Strong background in SPC and DOE methodologies, GR&R," in md
    assert md.endswith("**About Rigetti**\n\nRigetti Computing is a pioneer in full-stack "
                       "quantum computing.\n")
    assert not jd.unsafe_markdown(md)
    plain = jd.unescape_markdown(md)
    assert "\\" not in plain and "GR&R" in plain and "flip chip" in plain


def test_lever_error_body():
    url = f"https://api.lever.co/v0/postings/leverco/{LEVER_ID}"
    with pytest.raises(jd.JDFetchError):
        fetch(LEVER_JOB, {url: {"ok": False, "error": "Document not found"}})


# ---------------------------------------------------------------- Ashby

ASHBY_URL = "https://api.ashbyhq.com/posting-api/job-board/fab2"


def test_ashby_matches_the_job_by_id():
    data = load("jd_ashby_board.json")
    out, http = fetch(ASHBY_JOB, {ASHBY_URL: data})
    assert [c[0] for c in http.calls] == [ASHBY_URL]
    assert out["source"] == "ashby"
    assert out["html"] == data["jobs"][1]["descriptionHtml"]
    assert out["markdown"].startswith(
        "**About fab2**\n\nThe fab2 team can build anything. We design all the hardware")
    assert "[Sam Zeloof](https://www.youtube.com/@SamZeloof)" in out["markdown"]


ETCH_ID = "ddeb1ae2-7342-40ec-a223-dce512d7f1a3"


def test_ashby_relevant_posting():
    """fab2's etch process posting (trimmed): real terms through the whole path."""
    job = {"id": f"Fab2 (formerly Atomic Semi):{ETCH_ID}", "company": "Fab2 (formerly Atomic Semi)",
           "url": f"https://jobs.ashbyhq.com/Fab2/{ETCH_ID}"}
    out, _ = fetch(job, {ASHBY_URL: load("jd_ashby_board.json")})
    md = out["markdown"]
    assert "**About the role**\n\nAs a Process Development Engineer, Etch at fab2" in md
    assert "\n- Experience operating dry etch, thin film deposition, and lithography tools\n" in md
    assert md.endswith("- Familiarity with key metrology such as ellipsometry, profilometry, "
                       "SEM, etc\n")
    assert not jd.unsafe_markdown(md)
    assert "R&D" in jd.unescape_markdown(md)


def test_ashby_plain_fallback_and_missing_posting():
    data = load("jd_ashby_board.json")
    data["jobs"][1]["descriptionHtml"] = ""
    data["jobs"][1]["descriptionPlain"] = "Line <one>\n\nLine two"
    out, _ = fetch(ASHBY_JOB, {ASHBY_URL: data})
    assert out["markdown"] == "Line \\<one>\n\nLine two\n"
    gone = dict(ASHBY_JOB, id="Fab2 (formerly Atomic Semi):00000000-dead",
                url="https://jobs.ashbyhq.com/Fab2/00000000-dead")
    with pytest.raises(jd.JDFetchError, match="no longer"):
        fetch(gone, {ASHBY_URL: load("jd_ashby_board.json")})


# ---------------------------------------------------------------- unsupported / failures

@pytest.mark.parametrize("company", ["SR Co", "Hand Co", "Odd Co", "Not Configured Inc"])
def test_unsupported_platforms_raise_jdunavailable_without_requests(company):
    http = FakeHttp({})
    with pytest.raises(jd.JDUnavailable) as err:
        jd.fetch_description({"id": f"{company}:1", "company": company,
                              "url": "https://example.com/jobs/1"}, http, companies=COMPANIES)
    assert http.calls == []
    assert err.value.reason


def test_custom_adapter_without_description_fetch(monkeypatch):
    monkeypatch.setattr(jd, "get_adapter", lambda platform, company: SimpleNamespace())
    with pytest.raises(jd.JDUnavailable):
        fetch({"id": "Custom Co:1", "company": "Custom Co", "url": "https://x.example/1"}, {})
    hook = SimpleNamespace(fetch_description=lambda company, job, http: "<p>From adapter</p>")
    monkeypatch.setattr(jd, "get_adapter", lambda platform, company: hook)
    out, _ = fetch({"id": "Custom Co:1", "company": "Custom Co", "url": "https://x.example/1"}, {})
    assert out == {"html": "<p>From adapter</p>", "markdown": "From adapter\n", "source": "custom"}


@pytest.mark.parametrize("status,match", [(404, "no longer online"), (500, "fetch failed")])
def test_http_errors_become_fetch_errors(status, match):
    err = HttpError(f"HTTP {status}", status, GH_URL)
    with pytest.raises(jd.JDFetchError, match=match) as info:
        fetch(GH_JOB, {GH_URL: err})
    assert isinstance(info.value, jd.JDUnavailable)       # the UI catches one type
    assert info.value.platform == "greenhouse"


def test_not_a_dict_and_no_company():
    with pytest.raises(jd.JDUnavailable):
        jd.fetch_description("Micron:1", FakeHttp({}), companies=COMPANIES)
    with pytest.raises(jd.JDUnavailable):
        jd.fetch_description({"id": "x"}, FakeHttp({}), companies=COMPANIES)


def test_auto_uses_resolution_cache_then_url(tmp_path):
    # conftest points auto.STATE_PATH at tmp_path
    auto_src.STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    auto_src.STATE_PATH.write_text(json.dumps(
        {"Auto Co": {"platform": "greenhouse", "slug": "autoco-gh"}}), encoding="utf-8")
    job = {"id": "Auto Co:77", "company": "Auto Co", "url": "https://autoco.example/careers?gh_jid=77"}
    url = "https://boards-api.greenhouse.io/v1/boards/autoco-gh/jobs/77"
    out, http = fetch(job, {url: {"content": "&lt;p&gt;Auto&lt;/p&gt;"}})
    assert http.calls[0][0] == url and out["source"] == "greenhouse"
    auto_src.STATE_PATH.write_text("{}", encoding="utf-8")
    job = {"id": "Auto Co:abc-1", "company": "Auto Co", "url": "https://jobs.ashbyhq.com/autoco/abc-1"}
    board = {"jobs": [{"id": "abc-1", "descriptionHtml": "<p>Auto ashby</p>"}]}
    out, http = fetch(job, {"https://api.ashbyhq.com/posting-api/job-board/autoco": board})
    assert out["source"] == "ashby" and out["markdown"] == "Auto ashby\n"
    with pytest.raises(jd.JDUnavailable):
        fetch({"id": "Auto Co:1", "company": "Auto Co", "url": "https://autoco.example/x"}, {})


@pytest.mark.parametrize("url", [
    "https://greenhouse.io.evil.example/../jobs/1",
    "https://evil.example/x?h=greenhouse.io",
    "https://notlever.co/../../x/abc-def",
    "https://boards.greenhouse.io/..%2F..%2Fevil/jobs/55",
    "https://jobs.ashbyhq.com/../x/1",
    "https://jobs.lever.co.evil.example/acme/1",
    "javascript://boards.greenhouse.io/acme/jobs/1",
    "http://[bad",
    None,
])
def test_auto_refuses_unknown_hosts_and_bad_slugs(url):
    http = FakeHttp({})
    with pytest.raises(jd.JDUnavailable):
        jd.fetch_description({"id": "Auto Co:55", "company": "Auto Co", "url": url}, http,
                             companies=COMPANIES)
    assert http.calls == []


def test_board_from_url():
    assert jd.board_from_url("https://job-boards.greenhouse.io/acme/jobs/1") == ("greenhouse", "acme", None)
    assert jd.board_from_url("https://boards.eu.greenhouse.io/acme/jobs/1") == ("greenhouse", "acme", None)
    assert jd.board_from_url("https://jobs.eu.lever.co/acme/x") == ("lever", "acme", "eu")
    assert jd.board_from_url("https://JOBS.ASHBYHQ.COM/Acme_1/x") == ("ashby", "Acme_1", None)


@pytest.mark.parametrize("cache", [{"Auto Co": "greenhouse"}, {"Auto Co": ["x"]}, ["not", "a", "dict"],
                                   {"Auto Co": {"platform": "greenhouse", "slug": "../evil"}}])
def test_auto_bad_cache_entries_fall_back_to_the_url(cache):
    auto_src.STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    auto_src.STATE_PATH.write_text(json.dumps(cache), encoding="utf-8")
    job = {"id": "Auto Co:abc-1", "company": "Auto Co", "url": "https://jobs.ashbyhq.com/autoco/abc-1"}
    board = {"jobs": [{"id": "abc-1", "descriptionHtml": "<p>Auto ashby</p>"}]}
    out, _ = fetch(job, {"https://api.ashbyhq.com/posting-api/job-board/autoco": board})
    assert out["markdown"] == "Auto ashby\n"


@pytest.mark.parametrize("slug", ["", "../x", "a/b", "a b", "a?b=1", None])
def test_bad_configured_slug_is_a_fetch_error(slug):
    http = FakeHttp({})
    with pytest.raises(jd.JDFetchError, match="slug"):
        jd.fetch_description(GH_JOB, http, companies=[dict(LIGHTMATTER, slug=slug)])
    assert http.calls == []


@pytest.mark.parametrize("content", [
    '<p>See <a href="https://[company website]">our site</a></p>',
    '<p>hi <a href="http://[bad">t</a></p>',
    "<div>" * 3000 + "deep text" + "</div>" * 3000,
    "<ul><li>" * 600 + "deep item" + "</li></ul>" * 600,
    "<table><tr><td>" * 400 + "cell" + "</td></tr></table>" * 400,
])
def test_hostile_markup_never_escapes_the_contract(content):
    out, _ = fetch(GH_JOB, {GH_URL: {"content": html.escape(content)}})
    assert not jd.unsafe_markdown(out["markdown"]) and not LIVE_LT.search(out["markdown"])
    assert re.search(r"our site|t|deep text|deep item|cell", out["markdown"])


def test_any_unexpected_error_becomes_jdfetcherror(monkeypatch):
    def boom(*a, **k):
        raise RecursionError("maximum recursion depth exceeded")
    monkeypatch.setattr(jd, "html_to_markdown", boom)
    with pytest.raises(jd.JDFetchError, match="RecursionError"):
        fetch(GH_JOB, {GH_URL: {"content": "&lt;p&gt;x&lt;/p&gt;"}})
    monkeypatch.setattr(jd, "find_company", lambda *a, **k: (_ for _ in ()).throw(KeyError("x")))
    with pytest.raises(jd.JDFetchError):
        fetch(GH_JOB, {})


def test_company_lookup_uses_companies_yaml():
    """Without `companies`, the real config/companies.yaml is read (offline)."""
    assert jd.find_company("micron")["platform"] == "workday"
    with pytest.raises(jd.JDUnavailable):
        jd.find_company("No Such Company Anywhere")


def test_source_id():
    assert jd.source_id({"id": "Fab2 (formerly Atomic Semi):a-b", "company":
                         "Fab2 (formerly Atomic Semi)"}) == "a-b"
    assert jd.source_id({"id": "Micron:JR1", "company": "micron"}) == "JR1"


# ---------------------------------------------------------------- untrusted HTML

EVIL = (
    '<p onclick="steal()" style="x">Intro <b onmouseover="x()">bold</b></p>'
    '<script>alert("pwned")</script><style>body{display:none}</style>'
    '<iframe src="https://evil.example/frame">frame text</iframe>'
    '<img src="https://evil.example/pixel.gif" onerror="alert(2)" alt="logo">'
    '<svg onload="alert(3)"><circle/></svg>'
    '<object data="x.swf">obj</object><embed src="x.swf">'
    '<form action="https://evil.example"><input name="q"><button>Go</button></form>'
    '<a href="javascript:alert(4)">js link</a> <a href="https://ok.example/x" onclick="y()">ok link</a>'
    '<a href="data:text/html;base64,PHNjcmlwdD4=">data link</a>'
    '<!-- <script>alert(5)</script> -->'
    '<p>Literal text: &lt;script&gt;alert(6)&lt;/script&gt; and &lt;img src=x onerror=alert(7)&gt;'
    ' and 3 &lt; 4 &gt; 2</p>'
    '<noscript><p>noscript text</p></noscript><template><p>tpl</p></template>'
)


def test_untrusted_html_never_survives_as_live_html():
    md = jd.html_to_markdown(EVIL)
    # 1. no unescaped "<" anywhere (there is no code here), and the safety net agrees
    assert not LIVE_LT.search(md), md
    assert not jd.unsafe_markdown(md)
    # 2. active content is gone with its contents
    for gone in ('alert("pwned")', "display:none", "frame text", "pixel.gif", "alert(2)",
                 "alert(3)", "obj", "Go", "javascript:", "data:", "alert(4)", "alert(5)",
                 "steal", "onclick", "onmouseover", "onload", "noscript text", "tpl", "evil.example"):
        assert gone not in md, gone
    # 3. text survives; literal tags in the JD text only as backslash-escaped text
    assert "Intro **bold**" in md
    assert "js link" in md and "[ok link](https://ok.example/x)" in md and "data link" in md
    assert "logo" in md                                   # image -> its alt text
    assert r"Literal text: \<script>alert(6)\</script> and \<img src=x onerror=alert(7)>" in md
    assert r"and 3 \< 4 > 2" in md


@pytest.mark.parametrize("raw,expected", [
    # Markdown syntax in the JD's text is escaped, so it never becomes a link/image/definition
    ("<p>[click](javascript:alert(1))</p>", r"\[click\](javascript:alert(1))"),
    ("<p>[click](data:text/html;base64,PHNjcmlwdD4=)</p>", r"\[click\](data:text/html;base64,PHNjcmlwdD4=)"),
    ("<p>[x]</p><p>[x]: javascript:alert(1)</p>", "\\[x\\]\n\n\\[x\\]: javascript:alert(1)"),
    ("<p>![t](https://evil.example/pixel.png)</p>", r"!\[t\](https://evil.example/pixel.png)"),
    ('<img alt="![t](https://evil.example/p.png)" src="x">', r"!\[t\](https://evil.example/p.png)"),
    ("<p>\\[x\\](javascript:1)</p>", r"\\\[x\\\](javascript:1)"),       # text backslashes doubled
    ("<p>&lt;javascript:alert(1)&gt;</p>", r"\<javascript:alert(1)>"),    # no autolink
    ("<p>&#60;script&#62;x&#60;/script&#62;</p>", r"\<script>x\</script>"),
    ("<p>&amp;#60;script&amp;#62; &amp;lt;b&amp;gt; AT&amp;T</p>", r"\&#60;script\&#62; \&lt;b\&gt; AT&T"),
    ("<p>&lt;![CDATA[x]]&gt; &lt;!-- c --&gt;</p>", r"\<!\[CDATA\[x\]\]> \<!-- c -->"),
    ("<p>use `rm -rf` here</p>", r"use \`rm -rf\` here"),
    ("<p>a*b*c and snake_case</p>", r"a\*b\*c and snake\_case"),
    # hostile hrefs: the link is dropped, its text kept
    ('<a href="http://a.com/x) [y](javascript:alert(1)">t</a>', "t"),
    ('<a href="http://a.com/x\n\n[y](javascript:alert(1))">t</a>', "t"),
    ('<a href="http://a.com/ x">t</a>', "t"),
    ('<a href="http://[bad">t</a>', "t"),
    ('<a href="https://[company website]">our site</a>', "our site"),
    ('<a href="mailto:x@y.com?body=<script>">m</a>', "m"),
    ('<a href="https://a.com/x&quot;y">q</a>', "q"),
    ('<a href="/relative/path">rel</a>', "rel"),
    ('<a href="  JAVASCRIPT:alert(1)">js</a>', "js"),
    ('<a href="https://ok.com" title="x&quot; onmouseover=&quot;alert(1)">t</a>', "[t](https://ok.com)"),
    ('<a href="https://ok.com">&lt;img src=x onerror=alert(1)&gt;</a>',
     r"[\<img src=x onerror=alert(1)>](https://ok.com)"),
    ('<a href="mailto:jobs@example.com">mail us</a>', "[mail us](mailto:jobs@example.com)"),
])
def test_markdown_escaping_and_links(raw, expected):
    md = jd.html_to_markdown(raw)
    assert md == expected + "\n"
    assert not jd.unsafe_markdown(md)


def test_code_with_markup_characters_becomes_escaped_text():
    """Code holding "<", "[" or "]" is not kept as code: a renderer that loses
    track of the fence would otherwise see live HTML (round 3, BLOCKING 1)."""
    md = jd.html_to_markdown("<pre><code>&lt;script&gt;alert(1)&lt;/script&gt;</code></pre>")
    assert md == "\\<script>alert(1)\\</script>\n"
    md = jd.html_to_markdown("<p>run <code>&lt;img src=x onerror=alert(1)&gt;</code> now</p>")
    assert md == "run \\<img src=x onerror=alert(1)> now\n"
    md = jd.html_to_markdown("<p>see <code>a[0]</code></p>")
    assert md == "see a\\[0\\]\n"
    assert not jd.unsafe_markdown(md)


def test_plain_code_stays_code():
    assert jd.html_to_markdown("<p>run <code>make all</code> now</p>") == "run `make all` now\n"
    md = jd.html_to_markdown("<pre><code>for i in range(3):\n    print(i)</code></pre>")
    assert md == "```\nfor i in range(3):\n    print(i)\n```\n"


def test_code_cannot_break_out_of_its_fence():
    md = jd.html_to_markdown("<pre>```\nprint(1)\n````\nx</pre>")
    assert md == "~~~~~\n```\nprint(1)\n````\nx\n~~~~~\n"        # "~" starts no line inside
    md = jd.html_to_markdown("<pre>~~~\nx = 1\n</pre>")
    assert md == "````\n~~~\nx = 1\n````\n"
    md = jd.html_to_markdown("<pre>```\n~~~~\nx</pre>")              # both start lines
    assert md == "`````\n```\n~~~~\nx\n`````\n"
    md = jd.html_to_markdown("<p><code>a ``x`` b\ny</code></p>")
    assert md == "``` a ``x`` b y ```\n"                              # one line, longer delimiter
    md = jd.html_to_markdown("<pre>```\n&lt;script&gt;alert(1)&lt;/script&gt;\n````\nx</pre>")
    assert md == "\\`\\`\\`\n\\<script>alert(1)\\</script>\n\\`\\`\\`\\`\nx\n"


def test_code_inside_table_and_list_stays_safe():
    md = jd.html_to_markdown("<table><tr><td><pre>&lt;script&gt;x&lt;/script&gt;\n"
                             "&lt;img onerror=1&gt;</pre></td></tr></table>"
                             "<ul><li>item<pre>&lt;b&gt;\nmore</pre></li></ul>")
    assert not jd.unsafe_markdown(md)
    md = jd.html_to_markdown("<table><tr><td><code>x|y</code></td><td>[a]</td></tr></table>")
    assert md == "|  |  |\n| --- | --- |\n| x\\|y | \\[a\\] |\n"   # code in a cell: text


def test_list_item_starting_with_pre_keeps_its_formatting():
    md = jd.html_to_markdown("<ul><li><pre>line1\nline2</pre></li><li>two</li></ul><p>after</p>")
    assert md == "- ```\n  line1\n  line2\n  ```\n- two\n\nafter\n"


def test_unsafe_markdown_detector():
    """Conservative: it does not follow fences or code spans, so anything that
    would be HTML, an image, a reference definition or an unsafe link if the
    renderer lost track of them counts."""
    unsafe = jd.unsafe_markdown
    assert unsafe("a <b>") and unsafe("a </b>") and unsafe("<!-- c -->") and unsafe("<?php")
    assert unsafe("![x](https://e.example/p.png)")
    assert unsafe("[x](javascript:alert(1))")
    assert unsafe("[x](https://ok.example/a b)")                  # target must end with ")"
    assert unsafe("[x]: https://e.example")
    assert unsafe("```\n<script>\n```\n")                         # inside a fence too
    assert unsafe("~~~\n<script>\n~~~\n")
    assert unsafe("`<i>`")                                          # inside a code span too
    assert unsafe(None) and unsafe(b"x")
    assert not unsafe(r"a \<b> \![x\] [ok](https://ok.example) \\\<i> 3 < 4")
    assert unsafe(r"a \\<b>")                                       # escaped backslash, live "<"
    assert not unsafe("```\nprint(1)\n```\n")


def test_fallback_to_escaped_plain_text(monkeypatch):
    def broken(self, soup):
        raise RecursionError("deep")
    monkeypatch.setattr(jd._Converter, "convert_soup", broken)
    md = jd.html_to_markdown('<p>Use <b>[x](javascript:1)</b> &lt;script&gt; a_b</p>'
                             '<a href="https://ok.example">link</a>')
    assert md == "Use \\[x\\](javascript:1) \\<script> a\\_b\nlink\n"
    assert not jd.unsafe_markdown(md)


def test_unescape_markdown_for_plain_text():
    md = jd.html_to_markdown("<p>C++ &lt;b&gt; [x] a_b `c` AT&amp;T &amp;lt;</p>")
    assert jd.unescape_markdown(md) == "C++ <b> [x] a_b `c` AT&T &lt;\n"


def test_untrusted_greenhouse_content_through_fetch():
    """Greenhouse escapes its HTML: unescaping must not turn text into tags."""
    content = html.escape('<p>Role</p><script>alert(1)</script>'
                          '<p>&lt;script&gt;alert(2)&lt;/script&gt;</p>')
    out, _ = fetch(GH_JOB, {GH_URL: {"content": content}})
    assert "<script>alert(1)</script>" in out["html"]     # the original is kept as-is (untrusted)
    assert not LIVE_LT.search(out["markdown"]) and not jd.unsafe_markdown(out["markdown"])
    assert "alert(1)" not in out["markdown"]
    assert r"\<script>alert(2)\</script>" in out["markdown"]


def test_markdown_text_is_sanitized():
    md = jd.html_to_markdown("<p>bad\x00char\x1b and \ud800 surrogate</p><p></p><p></p><p>end</p>")
    assert "\x00" not in md and "\x1b" not in md and "\ud800" not in md
    md.encode("utf-8")                                    # no lone surrogates left
    assert md.endswith("end\n") and "\n\n\n" not in md
    assert jd.html_to_markdown("") == "" and jd.html_to_markdown("   ") == ""


def test_empty_paragraphs_separate_bare_text_lines():
    """Workday trailers: text nodes separated only by empty <p> elements."""
    md = jd.html_to_markdown('<p>Intro</p>Job Req Type: Experienced<p style="x">   </p>'
                             'Required Travel: Yes<p></p><p></p>Shift Type: Days')
    assert md == "Intro\n\nJob Req Type: Experienced\nRequired Travel: Yes\n\nShift Type: Days\n"


# ---------------------------------------------------------------- round 3 (T2)

# Reviewer reproducers: tilde fences and GFM table pipes used to let raw HTML through.
REVIEW_HTML = [
    ('<ul><li>~~~<pre>~~~\n&lt;img src=x onerror=alert(1)&gt;</pre></li></ul>',
     "- \\~\\~\\~\n\n  \\~\\~\\~\n  \\<img src=x onerror=alert(1)>\n"),
    ('<blockquote><p>~~~</p></blockquote><p>~~~</p>'
     '<pre>~~~\n&lt;script&gt;alert(1)&lt;/script&gt;</pre>',
     "> \\~\\~\\~\n\n\\~\\~\\~\n\n\\~\\~\\~\n\\<script>alert(1)\\</script>\n"),
    ('<table><tr><th>Tool</th><th>Use</th></tr><tr><td>'
     '<code>a|&lt;img src=x onerror=alert(1)&gt;</code></td><td>b</td></tr></table>',
     "| Tool | Use |\n| --- | --- |\n| a\\|\\<img src=x onerror=alert(1)> | b |\n"),
]

# Markdown that a renderer turns into live HTML: the checker must say unsafe.
REVIEW_PAGES = [
    "para\n\n    ```\n<img src=x onerror=alert(1)>\n",
    "a `b\nc` <img src=x onerror=alert(1)> `d`\n",
    "- x\n\n  ```\n\n<img src=x onerror=alert(1)>\n",
]


@pytest.mark.parametrize("raw,expected", REVIEW_HTML)
def test_tilde_fences_and_table_pipes_cannot_carry_html(raw, expected):
    md = jd.html_to_markdown(raw)
    assert md == expected
    assert not jd.unsafe_markdown(md) and not LIVE_LT.search(md)


@pytest.mark.parametrize("page", REVIEW_PAGES)
def test_checker_does_not_trust_fences_or_code_spans(page):
    assert jd.unsafe_markdown(page)


@pytest.mark.parametrize("raw,expected", [
    ("<p>~~~~~~~~~~</p><p>Section</p>", "\\~" * 10 + "\n\nSection\n"),   # decorative line
    ("<p>~~strike~~ and ~x~</p>", "\\~\\~strike\\~\\~ and \\~x\\~\n"),
    ("<p>a | b</p>", "a \\| b\n"),
    ("<p>Wow!</p>", "Wow!\n"),                                         # "!" alone: not escaped
    ('<p>Wow!<a href="https://ok.example">x</a></p>', "Wow\\![x](https://ok.example)\n"),
    ('<p>a!<img alt="[t](https://e.example/p.png)" src="x"></p>', "a!\\[t\\](https://e.example/p.png)\n"),
])
def test_tildes_pipes_and_bangs_are_text(raw, expected):
    md = jd.html_to_markdown(raw)
    assert md == expected and not jd.unsafe_markdown(md)


def test_unescape_markdown_removes_the_new_escapes():
    md = jd.html_to_markdown('<p>~~~ a | b Wow!<a href="https://ok.example">x</a></p>')
    assert jd.unescape_markdown(md) == "~~~ a | b Wow![x](https://ok.example)\n"


# Generous bounds: they catch quadratic blow-ups (minutes), not slow CI runners.
SLOW = 20.0


@pytest.mark.parametrize("raw", [
    "<div>" * 200_000,                                     # 1 MB, never closed
    "<div>" * 100_000 + "</div>" * 100_000,
    ("<div>" * 1999 + "x" + "</div>" * 1999) * 50,          # just under MAX_TREE_DEPTH
    # A pre-scan of the HTML under-counted these (round 4); the guard counts
    # bs4's own stack, so they fall back to plain text quickly.
    "<div>x<!--</div>-->" * 52_600,                        # 1 MB
    "<div>x</x>" * 100_000,                                # stray end tags
    "<div>x<script></div></script>" * 35_000,
    '<div title="></b>">x' * 50_000,                       # ">" in a quoted value
    "<div>" * 1999 + "x<!---->" * 100_000,                 # many nodes under deep nesting
])
def test_deep_or_costly_markup_is_bounded(raw):
    import time
    start = time.perf_counter()
    md = jd.html_to_markdown(raw)
    assert time.perf_counter() - start < SLOW
    assert not jd.unsafe_markdown(md)


def test_no_quadratic_step_before_the_parser(monkeypatch):
    """BLOCKING (round 4): a regex pre-scan took 35 s on "<a"*50_000. Nothing
    of jd's own may be slow on 1 MB of unclosed tags (html.parser itself is
    quadratic on this in Python 3.12.1, so it is stubbed out here)."""
    import time
    def no_parse(*a, **k):
        raise jd._TreeTooBig("stub")
    monkeypatch.setattr(jd, "_GuardedSoup", no_parse)
    monkeypatch.setattr(jd, "html_text", lambda raw: "text")
    start = time.perf_counter()
    assert jd.html_to_markdown("<a" * 500_000) == "text\n"
    assert time.perf_counter() - start < SLOW


@pytest.mark.parametrize("limit", ["MAX_TREE_DEPTH", "MAX_TREE_COST"])
def test_tree_guard_falls_back_to_plain_text(monkeypatch, limit):
    raw = "<div><div><p><b>bold</b> [x]</p></div></div>"
    assert jd.html_to_markdown(raw) == "**bold** \\[x\\]\n"
    monkeypatch.setattr(jd, limit, 2)
    assert jd.html_to_markdown(raw) == "bold \\[x\\]\n"     # formatting lost, still escaped


def test_guarded_soup_counts_bs4s_stack():
    with pytest.raises(jd._TreeTooBig):
        jd._GuardedSoup("<b>" * (jd.MAX_TREE_DEPTH + 1), "html.parser")
    jd._GuardedSoup("<b>" * jd.MAX_TREE_DEPTH, "html.parser")       # the limit itself is fine


@pytest.mark.parametrize("raw,expected", [
    # NFC turns U+1FEF into "`": it must happen before the fence is chosen
    ("<pre>a\n&#x1FEF;&#x1FEF;&#x1FEF;&#x1FEF;\n&amp;lt;img src=x onerror=alert(1)&amp;gt; "
     "*em* _u_</pre><p>after</p>",
     "~~~~~\na\n````\n&lt;img src=x onerror=alert(1)&gt; *em* _u_\n~~~~~\n\nafter\n"),
    # ... and U+037E into ";": "&lt" + U+037E must come out as an escaped entity
    ("<p>&amp;lt&#x37E;img src=x onerror=alert(1)&amp;gt&#x37E;</p>",
     "\\&lt;img src=x onerror=alert(1)\\&gt;\n"),
    ("<p>&#x1FEF;x&#x1FEF; &#x1FEF;&#x1FEF;&#x1FEF;</p>", "\\`x\\` \\`\\`\\`\n"),
    ('<p><a href="https://e.example/&#x1FEF;x">l</a></p>', "l\n"),   # href: NFC, then checked
])
def test_text_is_normalised_before_it_is_escaped(raw, expected):
    md = jd.html_to_markdown(raw)
    assert md == expected and not jd.unsafe_markdown(md)


def test_a_parser_failure_is_an_error_not_a_partial_text(monkeypatch):
    """LESSONS: a partial result is a failure. If bs4 rejects the markup and
    the fallback parser fails midway, html_to_markdown raises, so the user
    gets the paste box (JDFetchError), never half a description."""
    def rejected(*a, **k):
        raise ValueError("bs4 rejected the markup")
    monkeypatch.setattr(jd, "_GuardedSoup", rejected)
    real = jd._TextCollector.handle_starttag
    def fail_at_h2(self, tag, attrs):
        if tag == "h2":
            raise AssertionError("parser gave up")
        return real(self, tag, attrs)
    monkeypatch.setattr(jd._TextCollector, "handle_starttag", fail_at_h2)
    raw = "<p>Intro</p><p>Note here</p><h2>Requirements</h2><ul><li>PhD</li></ul>"
    with pytest.raises(AssertionError):
        jd.html_to_markdown(raw)
    with pytest.raises(jd.JDFetchError):
        fetch(GH_JOB, {GH_URL: {"content": html.escape(raw)}})


def test_marked_section_is_never_cut_short():
    """Python 3.12.1's html.parser raises on "<![x]"; newer ones read it as a
    bogus comment. Either an error or the whole text, never "Intro Note"."""
    raw = "<p>Intro</p><p>Note <![x] here</p><h2>Requirements</h2><ul><li>PhD</li></ul>"
    try:
        md = jd.html_to_markdown(raw)
    except Exception:
        return
    assert "PhD" in md and "Requirements" in md


_ALLOWED_TAGS = {"p", "ul", "ol", "li", "pre", "code", "blockquote", "table", "thead", "tbody",
                 "tr", "th", "td", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "em", "a",
                 "br", "hr", "s", "del"}


@pytest.mark.parametrize("raw", [r for r, _ in REVIEW_HTML] + [
    EVIL,
    "<pre>```\nprint(1)\n````\nx</pre><pre>~~~\ny\n</pre>",
    "<ul><li><pre>line1\nline2</pre></li><li>two</li></ul>",
    '<p>Wow!<a href="https://ok.example">x</a> | ~~a~~</p>',
])
def test_rendered_with_html_enabled_gives_no_live_html(raw):
    """Defence in depth, checked with a real CommonMark renderer when one is
    installed (markdown-it-py is not a project dependency)."""
    markdown_it = pytest.importorskip("markdown_it")
    md = jd.html_to_markdown(raw)
    out = markdown_it.MarkdownIt("commonmark", {"html": True}).enable(
        ["table", "strikethrough"]).render(md)
    for m in re.finditer(r"<(/?)([A-Za-z][A-Za-z0-9]*)([^>]*)>", out):
        assert m.group(2).lower() in _ALLOWED_TAGS, (m.group(0), md)
        if m.group(2).lower() == "a" and not m.group(1):
            assert re.fullmatch(r' href="(https?://|mailto:)[^"]*"', m.group(3)), m.group(0)
        else:
            assert m.group(3).strip() in ("", 'class="language-"'), m.group(0)


# ---------------------------------------------------------------- round 5 (T2): child process

# Generous bounds: the limit plus process start and stop on a slow CI runner.
MARGIN = 20.0


def _hanging_converter(raw):
    """Runs in the child (importable as tests.test_jd._hanging_converter)."""
    import time
    time.sleep(300)
    return "never"


def _crashing_converter(raw):
    import os
    os._exit(3)


def _failing_converter(raw):
    raise ValueError("markup rejected")


def _junk_converter(raw):
    return 42


def test_normal_fetch_converts_in_a_child_with_the_same_markdown(real_child):
    data = load("jd_workday_detail.json")
    out, _ = fetch(ADI_JOB, {WD_DETAIL: data})
    assert out["markdown"] == jd.html_to_markdown(data["jobPostingInfo"]["jobDescription"])
    assert out["markdown"].startswith("**About Analog Devices**\n\n")


@pytest.mark.parametrize("raw", [EVIL] + [r for r, _ in REVIEW_HTML] + [
    load("jd_lever_posting_rigetti.json")["description"], "", "   "])
def test_child_conversion_matches_in_process(real_child, raw):
    assert jd.html_to_markdown_with_timeout(raw) == jd.html_to_markdown(raw)


def test_hanging_conversion_is_cut_off(real_child):
    import time
    start = time.monotonic()
    with pytest.raises(jd.JDFetchError, match="took too long to convert"):
        jd.html_to_markdown_with_timeout("<p>x</p>", seconds=3, reader=_hanging_converter)
    assert 3 <= time.monotonic() - start < 3 + MARGIN


def test_hanging_conversion_through_fetch_is_a_fetch_error(real_child, monkeypatch):
    real = jd.html_to_markdown_with_timeout
    monkeypatch.setattr(jd, "html_to_markdown_with_timeout",
                        lambda raw, seconds=None, **k: real(raw, 2, reader=_hanging_converter, **k))
    with pytest.raises(jd.JDFetchError, match="took too long") as info:
        fetch(ADI_JOB, {WD_DETAIL: load("jd_workday_detail.json")})
    assert info.value.platform == "workday"


@pytest.mark.parametrize("reader,match", [
    (_crashing_converter, "converter stopped"),
    (_failing_converter, r"could not convert the description \(ValueError: markup rejected\)"),
    (_junk_converter, "converter stopped"),
])
def test_crashing_or_failing_conversion_is_a_fetch_error(real_child, reader, match):
    import time
    start = time.monotonic()
    with pytest.raises(jd.JDFetchError, match=match):
        jd.html_to_markdown_with_timeout("<p>x</p>", seconds=60, reader=reader)
    assert time.monotonic() - start < MARGIN       # a crash doesn't wait out the 60 s


@pytest.mark.parametrize("value,expected", [
    (5, 5.0), ("2.5", 2.5), (-1, 0.0), (float("inf"), jd.MAX_CONVERT_TIMEOUT),
    (float("nan"), jd.CONVERT_TIMEOUT), ("soon", jd.CONVERT_TIMEOUT), (None, jd.CONVERT_TIMEOUT),
])
def test_convert_timeout_values(value, expected):
    assert jd._convert_timeout(value) == expected


def test_the_test_hook_is_never_used_in_production():
    import inspect
    assert "reader" not in inspect.signature(jd.fetch_description).parameters
    assert jd.CONVERT_TIMEOUT == 15.0
    src = inspect.getsource(jd.fetch_description)
    assert 'html_to_markdown_with_timeout(raw or "", platform=platform)' in src
    root = Path(__file__).resolve().parent.parent
    for path in list((root / "apptracker").glob("*.py")) + list((root / "scraper").rglob("*.py")):
        if path.name != "jd.py":
            assert "reader=" not in path.read_text(encoding="utf-8") or path.name == "cvtext.py", path


def test_the_daily_scrape_never_imports_jd():
    """The scheduled scrape (python -m scraper) must not load the tracker's JD code."""
    import subprocess
    import sys
    root = Path(__file__).resolve().parent.parent
    code = ("import sys, scraper.__main__, scraper.pipeline, scraper.export, scraper.store, "
            "scraper.classify, scraper.sources; print('scraper.jd' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True,
                         text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "False"
