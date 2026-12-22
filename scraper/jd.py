"""Fetch one job's full description (TRACKER_SPEC.md section 7).

    fetch_description(job, http=None) -> {"html": str | None, "markdown": str, "source": platform}

`job` is one record of site/data/jobs.json (`id` "<company>:<source_id>",
`company`, `url`, ...). The company's entry in config/companies.yaml decides the
platform. One job per call, only when the user asks (Saved / Applied / "Fetch
JD"); never in bulk. All requests go through scraper.http.HttpClient.

Per platform (field names checked on live responses, 2026-12-22):
- workday:    GET https://{host}/wday/cxs/{tenant}/{site}{externalPath}
              -> jobPostingInfo.jobDescription (HTML). site + externalPath come
              from the job URL https://{host}/en-US/{site}{externalPath}.
- greenhouse: GET https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{id}
              -> content (HTML, entity-escaped: unescaped here).
- lever:      GET https://api.lever.co/v0/postings/{slug}/{id}   (api.eu.lever.co
              for `region: eu`) -> description (HTML), lists[] {text, content
              (<li> HTML)}, additional (HTML); *Plain variants as fallback.
- ashby:      GET https://api.ashbyhq.com/posting-api/job-board/{slug}
              -> jobs[] with descriptionHtml / descriptionPlain; matched by id.
              The public posting API has no single-job endpoint.
- custom:     the adapter's own `fetch_description(company, job, http)` if it
              has one.
- smartrecruiters (robots.txt disallows the API), manual, unknown platforms
  and anything that fails: JDUnavailable, so the UI shows the paste box.
Careers-page HTML is never fetched.

The returned `html` is the feed's original HTML and is UNTRUSTED: never insert
it into a page. `markdown` is safe to show as text: <script>/<style>/<iframe>/
<object>/<embed>/<form>/<img> ... are dropped with their content, links keep
only http(s)/mailto targets, and every "<" that could open an HTML tag, comment
or declaration ("<" followed by a letter, "/", "!" or "?") is written as
"&lt;". So the Markdown contains no HTML tag at all, even if a renderer with
HTML enabled were used; text such as "<script>" in a JD survives only as the
escaped text "&lt;script>".
"""
from __future__ import annotations

import html as htmlmod
import re
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from markdownify import MarkdownConverter

from scraper.http import HttpClient, HttpError
from scraper.sources import get_adapter
from scraper.sources import ashby as ashby_src
from scraper.sources import auto as auto_src
from scraper.sources import greenhouse as gh_src
from scraper.sources import lever as lever_src
from scraper.sources import workday as wd_src

COMPANIES_FILE = Path(__file__).resolve().parent.parent / "config" / "companies.yaml"
SUPPORTED = ("workday", "greenhouse", "lever", "ashby")

# Removed together with everything inside them.
_DROP_TAGS = ("script", "style", "iframe", "frame", "frameset", "object", "embed", "applet",
              "noscript", "template", "form", "input", "button", "select", "textarea",
              "link", "meta", "base", "svg", "math", "canvas", "audio", "video", "source",
              "track", "head", "title")
_SAFE_SCHEMES = ("http", "https", "mailto")
# "<" that could start a tag, end tag, comment, declaration or processing instruction.
_TAG_OPEN_RE = re.compile(r"<(?=[A-Za-z/!?])")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_BLANKS_RE = re.compile(r"\n{3,}")
_LOCALE_RE = re.compile(r"^[a-z]{2}(?:-[A-Za-z]{2,4})?$")


class JDUnavailable(Exception):
    """No description can be fetched automatically for this job: show the
    paste box. `reason` is a short sentence for the UI."""

    def __init__(self, reason: str, platform: str | None = None):
        super().__init__(reason)
        self.reason = reason
        self.platform = platform


class JDFetchError(JDUnavailable):
    """The platform is supported but this fetch failed (network error, posting
    gone, unexpected response, empty description)."""


# ---------------------------------------------------------------- public API

def fetch_description(job: dict, http: HttpClient | None = None, *,
                      companies: list[dict] | None = None,
                      companies_path: str | Path | None = None) -> dict:
    """{"html": original HTML or None, "markdown": safe Markdown, "source": platform}.

    Raises JDUnavailable (unsupported platform / company not configured) or
    JDFetchError (a subclass: the fetch itself failed). Never anything else for
    bad input or network trouble.
    """
    if not isinstance(job, dict):
        raise JDUnavailable("not a job record")
    company = find_company(job.get("company"), companies, companies_path)
    platform = str(company.get("platform") or "").strip().lower()
    if platform == "auto":
        company, platform = _resolve_auto(company, job)
    if platform == "smartrecruiters":
        raise JDUnavailable("SmartRecruiters descriptions are not fetched (its robots.txt "
                            "disallows the API); paste the description", platform)
    if platform == "manual":
        raise JDUnavailable(f"{company.get('name')} is a manual company; paste the description",
                            platform)
    http = http or HttpClient()
    try:
        if platform == "workday":
            raw = _workday(company, job, http)
        elif platform == "greenhouse":
            raw = _greenhouse(company, job, http)
        elif platform == "lever":
            raw = _lever(company, job, http)
        elif platform == "ashby":
            raw = _ashby(company, job, http)
        elif platform == "custom":
            raw = _custom(company, job, http)
        else:
            raise JDUnavailable(f"no description fetch for platform {platform!r}; "
                                f"paste the description", platform)
    except JDUnavailable:
        raise
    except HttpError as exc:
        if exc.status in (404, 410):
            raise JDFetchError("the posting is no longer online; paste the description",
                               platform) from exc
        raise JDFetchError(f"fetch failed: {exc}", platform) from exc
    except Exception as exc:  # unexpected shape, bad config, network library errors
        raise JDFetchError(f"fetch failed: {type(exc).__name__}: {exc}", platform) from exc
    raw = _clean_text(raw) if raw else raw
    markdown = html_to_markdown(raw or "")
    if not markdown.strip():
        raise JDFetchError("the platform returned an empty description; paste it", platform)
    return {"html": raw, "markdown": markdown, "source": platform}


def find_company(name: Any, companies: list[dict] | None = None,
                 companies_path: str | Path | None = None) -> dict:
    """The companies.yaml entry whose name equals `name` (case-insensitive)."""
    if not name or not isinstance(name, str):
        raise JDUnavailable("the job has no company")
    if companies is None:
        from scraper.__main__ import load_companies   # same loader as the scraper CLI
        try:
            companies = load_companies(Path(companies_path) if companies_path else COMPANIES_FILE)
        except Exception as exc:
            raise JDUnavailable(f"cannot read companies.yaml: {exc}") from exc
    want = name.strip().lower()
    for entry in companies:
        if isinstance(entry, dict) and str(entry.get("name", "")).strip().lower() == want:
            return entry
    raise JDUnavailable(f"{name} is not in config/companies.yaml; paste the description")


def source_id(job: dict) -> str:
    """The part of `id` after "<company>:"."""
    jid = str(job.get("id") or "")
    company = str(job.get("company") or "")
    if company and jid.startswith(company + ":"):
        return jid[len(company) + 1:]
    return jid.rpartition(":")[2] if ":" in jid else jid


# ---------------------------------------------------------------- HTML -> Markdown

def sanitize_soup(soup: BeautifulSoup) -> BeautifulSoup:
    """Drop active content and every attribute except safe link targets. In place."""
    for tag in soup.find_all(_DROP_TAGS):
        tag.decompose()
    for img in soup.find_all("img"):
        alt = (img.get("alt") or "").strip()
        img.replace_with(alt)            # no remote images in the saved JD
    for block in soup.find_all(["p", "div"]):
        if not block.get_text(strip=True) and not block.find("br"):
            # Workday separates bare text lines with empty <p>s; without this
            # "Type: Experienced<p></p>Required Travel" runs together.
            block.replace_with(soup.new_tag("br"))
    for tag in soup.find_all(True):
        keep: dict[str, Any] = {}
        if tag.name == "a":
            href = str(tag.get("href") or "").strip()
            scheme = urlsplit(href).scheme.lower() if href else ""
            if href and scheme in _SAFE_SCHEMES:
                keep["href"] = href
        if tag.name in ("td", "th"):
            for attr in ("colspan", "rowspan"):
                if tag.get(attr):
                    keep[attr] = tag.get(attr)
        tag.attrs = keep                  # removes on*, style, class, src, ...
    return soup


class _Converter(MarkdownConverter):
    def convert_a(self, el, text, *args, **kwargs):
        if not el.get("href"):           # unsafe or missing target: text only
            return text
        return super().convert_a(el, text, *args, **kwargs)


def html_to_markdown(raw_html: str) -> str:
    """Untrusted HTML -> Markdown with no live HTML (see the module docstring)."""
    if not raw_html or not raw_html.strip():
        return ""
    soup = sanitize_soup(BeautifulSoup(raw_html, "html.parser"))
    md = _Converter(heading_style="ATX", bullets="-", autolinks=False,
                    escape_misc=False, strip=None).convert_soup(soup)
    return finish_markdown(md)


def finish_markdown(md: str) -> str:
    """Neutralize tag openers, control chars; tidy whitespace."""
    md = _clean_text(md).replace("\u00a0", " ").replace("\r\n", "\n").replace("\r", "\n")
    md = _TAG_OPEN_RE.sub("&lt;", md)
    lines = [line.rstrip() for line in md.split("\n")]
    md = _BLANKS_RE.sub("\n\n", "\n".join(lines)).strip()
    return md + "\n" if md else ""


def plain_to_html(text: str) -> str:
    """Plain text -> minimal escaped HTML paragraphs (for feeds without HTML)."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    return "".join("<p>" + htmlmod.escape(p).replace("\n", "<br>") + "</p>" for p in paras)


def _clean_text(text: str) -> str:
    """Lone surrogates and control characters out (LESSONS: sanitize feed text)."""
    text = str(text).encode("utf-8", "replace").decode("utf-8", "replace")
    return _CTRL_RE.sub("", unicodedata.normalize("NFC", text))


# ---------------------------------------------------------------- platforms

def _workday_path(company: dict, url: str) -> tuple[str, str]:
    """(site, externalPath) from https://{host}/[en-US/]{site}{externalPath}."""
    host, _tenant = wd_src._host_tenant(company)
    sites = wd_src.sites_of(company)
    parts = urlsplit(url or "")
    if parts.netloc.lower() != host:
        raise JDFetchError(f"job URL host {parts.netloc!r} is not {host!r}", "workday")
    segs = parts.path.split("/")[1:]          # keep encoding as in the URL
    if segs and _LOCALE_RE.match(segs[0]) and segs[0] not in sites:
        segs = segs[1:]
    if not segs:
        raise JDFetchError(f"cannot read the Workday site from {url!r}", "workday")
    by_lower = {s.lower(): s for s in sites}
    site = by_lower.get(segs[0].lower())
    if site is None:
        raise JDFetchError(f"site {segs[0]!r} in the job URL is not one of {sites}", "workday")
    path = "/" + "/".join(segs[1:])
    if not path.startswith("/job/") or len(path) <= len("/job/"):
        raise JDFetchError(f"no job path in {url!r}", "workday")
    return site, path


def _workday(company: dict, job: dict, http: HttpClient) -> str:
    host, tenant = wd_src._host_tenant(company)
    site, path = _workday_path(company, str(job.get("url") or ""))
    data = http.get_json(wd_src.detail_url(host, tenant, site, path), headers=wd_src.DETAIL_HEADERS)
    info = (data or {}).get("jobPostingInfo") if isinstance(data, dict) else None
    if not isinstance(info, dict):
        raise JDFetchError("Workday response has no jobPostingInfo", "workday")
    desc = info.get("jobDescription")
    if not isinstance(desc, str):
        raise JDFetchError("Workday response has no jobDescription", "workday")
    return desc


def _greenhouse_id(job: dict) -> str:
    sid = source_id(job)
    if sid.isdigit():
        return sid
    parts = urlsplit(str(job.get("url") or ""))
    gh = parse_qs(parts.query).get("gh_jid")
    if gh and gh[0].isdigit():
        return gh[0]
    m = re.search(r"/jobs/(\d+)", parts.path)
    if m:
        return m.group(1)
    raise JDFetchError(f"no Greenhouse job id in {job.get('id')!r}", "greenhouse")


def _greenhouse(company: dict, job: dict, http: HttpClient) -> str:
    slug = str(company.get("slug") or "").strip()
    if not slug:
        raise JDFetchError("greenhouse company needs 'slug'", "greenhouse")
    data = http.get_json(gh_src.API.format(slug=slug) + f"/jobs/{_greenhouse_id(job)}")
    content = data.get("content") if isinstance(data, dict) else None
    if not isinstance(content, str):
        raise JDFetchError("Greenhouse response has no content", "greenhouse")
    return htmlmod.unescape(content)


def _lever(company: dict, job: dict, http: HttpClient) -> str:
    slug = str(company.get("slug") or "").strip()
    if not slug:
        raise JDFetchError("lever company needs 'slug'", "lever")
    sid = source_id(job)
    if not re.fullmatch(r"[A-Za-z0-9\-]+", sid or ""):
        raise JDFetchError(f"bad Lever posting id {sid!r}", "lever")
    base = lever_src.postings_url(company).split("?", 1)[0]
    lever_src._pace()                     # Lever robots.txt Crawl-delay
    data = http.get_json(f"{base}/{sid}")
    if not isinstance(data, dict) or data.get("ok") is False or "id" not in data:
        raise JDFetchError(f"unexpected Lever response: {str(data)[:120]}", "lever")
    return lever_html(data)


def lever_html(posting: dict) -> str:
    """description + lists (heading + <ul>) + additional, as one HTML string."""
    def part(html_key: str, plain_key: str) -> str:
        value = posting.get(html_key)
        if isinstance(value, str) and value.strip():
            return value
        plain = posting.get(plain_key)
        return plain_to_html(plain) if isinstance(plain, str) else ""

    out = [part("description", "descriptionPlain")]
    for item in posting.get("lists") or []:
        if not isinstance(item, dict):
            continue
        heading = str(item.get("text") or "").strip()
        content = str(item.get("content") or "")
        if heading:
            out.append(f"<h3>{htmlmod.escape(heading)}</h3>")
        if content.strip():
            out.append(f"<ul>{content}</ul>" if "<li" in content.lower() and "<ul" not in
                       content.lower() else content)
    out.append(part("additional", "additionalPlain"))
    return "\n".join(p for p in out if p)


def _ashby(company: dict, job: dict, http: HttpClient) -> str:
    slug = str(company.get("slug") or "").strip()
    if not slug:
        raise JDFetchError("ashby company needs 'slug'", "ashby")
    wanted = {source_id(job)}
    url_id = ashby_src._id_from_url(str(job.get("url") or ""))
    if url_id:
        wanted.add(url_id)
    data = http.get_json(ashby_src.board_url(company))
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise JDFetchError("unexpected Ashby response", "ashby")
    for raw in data["jobs"]:
        if not isinstance(raw, dict):
            continue
        rid = raw.get("id") or ashby_src._id_from_url(raw.get("jobUrl") or "")
        if rid and str(rid) in wanted:
            desc = raw.get("descriptionHtml")
            if isinstance(desc, str) and desc.strip():
                return desc
            plain = raw.get("descriptionPlain")
            if isinstance(plain, str) and plain.strip():
                return plain_to_html(plain)
            raise JDFetchError("Ashby posting has no description", "ashby")
    raise JDFetchError("the posting is no longer on the Ashby board; paste the description",
                       "ashby")


def _custom(company: dict, job: dict, http: HttpClient) -> str:
    adapter = get_adapter("custom", company)
    fetch = getattr(adapter, "fetch_description", None)
    if not callable(fetch):
        raise JDUnavailable(f"the {company.get('adapter')} adapter has no description fetch; "
                            f"paste the description", "custom")
    result = fetch(company, job, http)
    if not isinstance(result, str):
        raise JDFetchError("custom adapter returned no description", "custom")
    return result


def _resolve_auto(company: dict, job: dict) -> tuple[dict, str]:
    """platform: auto -> the board cached in state/resolved_sources.json (read
    only), else the platform the job URL points to."""
    cached = auto_src.load_cache().get(company.get("name")) or {}
    platform = str(cached.get("platform") or "").lower()
    slug = cached.get("slug")
    if platform not in ("greenhouse", "lever", "ashby") or not slug:
        host = urlsplit(str(job.get("url") or "")).netloc.lower()
        path = [p for p in urlsplit(str(job.get("url") or "")).path.split("/") if p]
        platform = ("greenhouse" if "greenhouse.io" in host else
                    "lever" if host.endswith("lever.co") else
                    "ashby" if host.endswith("ashbyhq.com") else "")
        slug = path[0] if path else None
        if not platform or not slug:
            raise JDUnavailable(f"{company.get('name')}: board not resolved yet; paste the "
                                f"description", "auto")
    resolved = dict(company, platform=platform, slug=slug)
    return resolved, platform
