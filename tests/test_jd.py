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

# Anything that could become live HTML when the Markdown is shown.
LIVE_HTML = re.compile(r"<[A-Za-z/!?]")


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
    assert not LIVE_HTML.search(md)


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
    assert "&lt;" not in md and not LIVE_HTML.search(md)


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


def test_ashby_plain_fallback_and_missing_posting():
    data = load("jd_ashby_board.json")
    data["jobs"][1]["descriptionHtml"] = ""
    data["jobs"][1]["descriptionPlain"] = "Line <one>\n\nLine two"
    out, _ = fetch(ASHBY_JOB, {ASHBY_URL: data})
    assert out["markdown"] == "Line &lt;one>\n\nLine two\n"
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
    # 1. nothing in the Markdown can open an HTML tag, comment or declaration
    assert not LIVE_HTML.search(md), md
    # 2. active content is gone with its contents
    for gone in ('alert("pwned")', "display:none", "frame text", "pixel.gif", "alert(2)",
                 "alert(3)", "obj", "Go", "javascript:", "data:", "alert(4)", "alert(5)",
                 "steal", "onclick", "onmouseover", "onload", "noscript text", "tpl", "evil.example"):
        assert gone not in md, gone
    # 3. text survives; literal tags in the JD text only as escaped text
    assert "Intro **bold**" in md
    assert "js link" in md and "[ok link](https://ok.example/x)" in md and "data link" in md
    assert "logo" in md                                   # image -> its alt text
    assert "Literal text: &lt;script>alert(6)&lt;/script> and &lt;img src=x onerror=alert(7)>" in md
    assert "3 < 4 > 2" in md                              # a bare "<" is harmless text


def test_untrusted_greenhouse_content_through_fetch():
    """Greenhouse escapes its HTML: unescaping must not turn text into tags."""
    content = html.escape('<p>Role</p><script>alert(1)</script>'
                          '<p>&lt;script&gt;alert(2)&lt;/script&gt;</p>')
    out, _ = fetch(GH_JOB, {GH_URL: {"content": content}})
    assert "<script>alert(1)</script>" in out["html"]     # the original is kept as-is (untrusted)
    assert not LIVE_HTML.search(out["markdown"])
    assert "alert(1)" not in out["markdown"]
    assert "&lt;script>alert(2)&lt;/script>" in out["markdown"]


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
