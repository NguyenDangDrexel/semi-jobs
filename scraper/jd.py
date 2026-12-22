r"""Fetch one job's full description (TRACKER_SPEC.md section 7).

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
it into a page.

`markdown` guarantee (CommonMark semantics; tests/test_jd.py checks each point):
1. Removed with their content: script, style, iframe, frame, object, embed,
   applet, noscript, template, form controls, svg, math, media, link/meta/base.
   Every attribute is dropped except a link's href.
2. Outside code, all text from the JD is escaped: \ ` [ ] < become
   \\ \` \[ \] \<, an "&" that starts an entity ("&lt;", "&#60;") becomes
   \&, and * _ are escaped. So JD text can never form an HTML tag, comment,
   autolink, link, image, reference definition, code span or entity.
3. The only links are those written by the converter, "[text](url)", with url
   accepted by safe_href(): http(s) with a host, or mailto, with no whitespace,
   control characters, quotes, backticks, backslashes, "(", ")", "[", "]",
   "<" or ">". Any other href (javascript:, data:, relative, malformed) is
   dropped and its text kept. There are no images: an <img> becomes its alt
   text, escaped.
4. Code (<pre>, <code>, <kbd>, <samp>) is kept literally, "<" included, in a
   fence longer than any backtick run inside it, or a one-line code span with a
   longer delimiter; a renderer shows code as text, never as HTML.
5. Safety net: the result is re-checked by unsafe_markdown(); anything that
   fails, and any converter error (e.g. absurd nesting), falls back to the
   JD's plain text with every special character escaped.
So the Markdown is safe for a renderer with HTML disabled, and even with HTML
enabled. For plain-text display or search use unescape_markdown(md).
"""
from __future__ import annotations

import html as htmlmod
import re
import unicodedata
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from bs4 import BeautifulSoup, Tag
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
MAX_DEPTH = 40                 # deeper tags are unwrapped (converter recursion)
MAX_HTML_CHARS = 1_000_000     # real JDs are < 100 kB
MAX_HREF = 2000
_SAFE_HREF_RE = re.compile(r"^(?:https?://|mailto:)[^\s\x00-\x1f\x7f-\x9f()<>\[\]\\\"'`]+$",
                           re.IGNORECASE)
_MD_ESCAPE_RE = re.compile(r"([\\`\[\]<])")
_ENTITY_RE = re.compile(r"&(?=#[0-9]{1,8};|#[xX][0-9A-Fa-f]{1,8};|[A-Za-z][A-Za-z0-9]{1,31};)")
_UNESCAPE_RE = re.compile(r"\\([!-/:-@\[-`{-~])")
_ESCAPED_RE = re.compile(r"\\.")
_SLUG_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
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

    Raises only JDUnavailable (unsupported platform / company not configured)
    or its subclass JDFetchError (the fetch or conversion failed). Any other
    exception, from bad input, config, network or markup, is turned into
    JDFetchError.
    """
    platform: str | None = None
    try:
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
            raise JDUnavailable(f"{company.get('name')} is a manual company; paste the "
                                f"description", platform)
        fetchers = {"workday": _workday, "greenhouse": _greenhouse, "lever": _lever,
                    "ashby": _ashby, "custom": _custom}
        if platform not in fetchers:
            raise JDUnavailable(f"no description fetch for platform {platform!r}; "
                                f"paste the description", platform)
        raw = fetchers[platform](company, job, http or HttpClient())
        raw = _clean_text(raw) if raw else raw
        markdown = html_to_markdown(raw or "")
    except JDUnavailable:
        raise
    except HttpError as exc:
        if exc.status in (404, 410):
            raise JDFetchError("the posting is no longer online; paste the description",
                               platform) from exc
        raise JDFetchError(f"fetch failed: {exc}", platform) from exc
    except Exception as exc:  # unexpected shape, bad config/URL, markup, network library
        raise JDFetchError(f"fetch failed: {type(exc).__name__}: {str(exc)[:200]}",
                           platform) from exc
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

def safe_href(href: Any) -> str | None:
    """`href` if it is a plain http(s)/mailto URL that can be written as a
    Markdown link destination as-is, else None (the link is dropped, its text
    kept)."""
    if not isinstance(href, str):
        return None
    href = href.strip()
    if not href or len(href) > MAX_HREF or not _SAFE_HREF_RE.match(href):
        return None
    try:
        parts = urlsplit(href)
        scheme = parts.scheme.lower()
        if scheme in ("http", "https"):
            return href if parts.hostname else None
        return href if scheme == "mailto" and len(href) > len("mailto:") else None
    except ValueError:                    # "http://[bad", bad port, ...
        return None


def escape_markdown_text(text: str) -> str:
    """Backslash-escape what could start HTML, a link, an image, a reference
    definition, a code span or an entity in Markdown text (not code)."""
    text = _MD_ESCAPE_RE.sub(r"\\\1", text)
    return _ENTITY_RE.sub(r"\\&", text)


def unescape_markdown(md: str) -> str:
    """Drop backslash escapes, for plain-text use (search, keyword match). The
    result is NOT safe Markdown any more."""
    return _UNESCAPE_RE.sub(r"\1", md or "")


def sanitize_soup(soup: BeautifulSoup) -> BeautifulSoup:
    """Drop active content and every attribute except safe link targets;
    flatten absurd nesting. In place."""
    for tag in soup.find_all(_DROP_TAGS):
        tag.decompose()
    _flatten_deep(soup, MAX_DEPTH)
    for img in soup.find_all("img"):
        alt = img.get("alt")
        img.replace_with(alt.strip() if isinstance(alt, str) else "")   # alt text only, escaped later
    for block in soup.find_all(["p", "div"]):
        if not block.get_text(strip=True) and not block.find("br"):
            # Workday separates bare text lines with empty <p>s; without this
            # "Type: Experienced<p></p>Required Travel" runs together.
            block.replace_with(soup.new_tag("br"))
    for tag in soup.find_all(True):
        keep: dict[str, Any] = {}
        if tag.name == "a":
            href = safe_href(tag.get("href"))
            if href:
                keep["href"] = href
        if tag.name in ("td", "th"):
            for attr in ("colspan", "rowspan"):
                value = tag.get(attr)
                if isinstance(value, str) and value.isdigit() and 0 < int(value) <= 20:
                    keep[attr] = value
        tag.attrs = keep                  # removes on*, style, class, src, title, ...
    return soup


def _flatten_deep(soup: BeautifulSoup, max_depth: int) -> None:
    """Unwrap every tag nested deeper than max_depth (its text stays), so the
    recursive converter can never hit the recursion limit."""
    deep = []
    stack = [(soup, 0)]
    while stack:
        node, depth = stack.pop()
        for child in node.children:
            if isinstance(child, Tag):
                if depth + 1 > max_depth:
                    deep.append(child)
                stack.append((child, depth + 1))
    for tag in deep:
        tag.unwrap()


class _Converter(MarkdownConverter):
    """markdownify with escaped text, checked links, no images, safe code fences."""

    def escape(self, text, parent_tags):
        # ours first (it doubles backslashes), then markdownify's * and _ escapes
        return super().escape(escape_markdown_text(text or ""), parent_tags)

    def convert_a(self, el, text, parent_tags):
        href = safe_href(el.get("href"))
        if not href or "_noformat" in parent_tags:
            return text                   # unsafe or missing target: text only
        el.attrs = {"href": href}
        return super().convert_a(el, text, parent_tags)

    def convert_img(self, el, text, parent_tags):
        alt = el.get("alt")
        return self.escape(alt if isinstance(alt, str) else "", parent_tags)

    def convert_code(self, el, text, parent_tags):
        if "_noformat" in parent_tags:
            return text
        # one line only: a line inside a code span could otherwise start a block
        return super().convert_code(el, re.sub(r"\s*\n\s*", " ", text), parent_tags)

    convert_kbd = convert_code
    convert_samp = convert_code

    def convert_pre(self, el, text, parent_tags):
        text = (text or "").strip("\n")
        if not text.strip():
            return ""
        longest = max((len(r) for r in re.findall(r"`+", text)), default=0)
        fence = "`" * max(3, longest + 1)    # no line inside can close the fence
        return f"\n\n{fence}\n{text}\n{fence}\n\n"


def html_to_markdown(raw_html: str) -> str:
    """Untrusted HTML -> safe Markdown (the guarantee is in the module docstring)."""
    if not raw_html or not str(raw_html).strip():
        return ""
    soup = BeautifulSoup(str(raw_html)[:MAX_HTML_CHARS], "html.parser")
    try:
        sanitize_soup(soup)
        md = finish_markdown(_Converter(heading_style="ATX", bullets="-", autolinks=False,
                                        escape_misc=False, sub_symbol="", sup_symbol="",
                                        strip=None).convert_soup(soup))
        if not unsafe_markdown(md):
            return md
    except Exception:                     # RecursionError, odd markup: fall back below
        pass
    return plain_markdown(_soup_text(soup))


_BLOCKS = ("p", "div", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table", "ul",
           "ol", "pre", "blockquote", "section", "article", "dt", "dd")


def _soup_text(soup: BeautifulSoup) -> str:
    """Plain text with a line break after each block element."""
    try:
        for tag in soup.find_all(_BLOCKS):
            tag.append("\n")
        text = soup.get_text()
    except Exception:
        text = soup.get_text("\n")
    return "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n"))


def plain_markdown(text: str) -> str:
    """Plain text as Markdown with every special character escaped (fallback)."""
    text = _clean_text(text or "")
    text = escape_markdown_text(text).replace("*", r"\*").replace("_", r"\_")
    return finish_markdown(text)


def finish_markdown(md: str) -> str:
    """Control chars out; tidy whitespace."""
    md = _clean_text(md).replace("\u00a0", " ").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in md.split("\n")]
    md = _BLANKS_RE.sub("\n\n", "\n".join(lines)).strip()
    return md + "\n" if md else ""


def unsafe_markdown(md: str) -> bool:
    """Safety net for html_to_markdown: True if, outside code, the Markdown has
    an unescaped "<", an image, a reference definition, or a link whose target
    is not safe_href(). Mirrors CommonMark's fences and code spans."""
    fence = None
    for line in md.split("\n"):
        stripped = re.sub(r"^(?:\s|>)*", "", line)
        opener = re.match(r"(`{3,}|~{3,})", stripped)
        if fence:
            if opener and stripped.strip() == opener.group(1) and \
                    opener.group(1)[0] == fence[0] and len(opener.group(1)) >= len(fence):
                fence = None
            continue
        if opener and not (opener.group(1)[0] == "`" and "`" in stripped[len(opener.group(1)):]):
            fence = opener.group(1)
            continue
        body = _ESCAPED_RE.sub("", _strip_code_spans(line))
        if "<" in body or "![" in body or re.match(r"\s*\[[^\]]*\]:", body):
            return True
        targets = re.findall(r"\]\(([^)]*)\)", body)
        if any(safe_href(t) != t for t in targets):
            return True
        if body.count("[") != len(targets) or body.count("]") != len(targets):
            return True
    return False


def _strip_code_spans(line: str) -> str:
    """The line without inline code spans (a backtick run closed by an equal run)."""
    out, i = [], 0
    for m in re.finditer(r"(?<!\\)`+", line):
        if m.start() < i:
            continue
        close = re.search(rf"(?<!`){m.group(0)}(?!`)", line[m.end():])
        if not close:
            continue
        out.append(line[i:m.start()])
        i = m.end() + close.end()
    out.append(line[i:])
    return "".join(out)


def plain_to_html(text: str) -> str:
    """Plain text -> minimal escaped HTML paragraphs (for feeds without HTML)."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    return "".join("<p>" + htmlmod.escape(p).replace("\n", "<br>") + "</p>" for p in paras)


def _clean_text(text: str) -> str:
    """Lone surrogates and control characters out (LESSONS: sanitize feed text)."""
    text = str(text).encode("utf-8", "replace").decode("utf-8", "replace")
    return _CTRL_RE.sub("", unicodedata.normalize("NFC", text))


# ---------------------------------------------------------------- platforms

def _slug(company: dict, platform: str) -> str:
    slug = str(company.get("slug") or "").strip()
    if not _SLUG_RE.match(slug):
        raise JDFetchError(f"{platform} company needs a valid 'slug' (got {slug!r})", platform)
    return slug


def _workday_path(company: dict, url: str) -> tuple[str, str]:
    """(site, externalPath) from https://{host}/[en-US/]{site}{externalPath}."""
    host, _tenant = wd_src._host_tenant(company)
    sites = wd_src.sites_of(company)
    try:
        parts = urlsplit(url or "")
    except ValueError as exc:
        raise JDFetchError(f"bad job URL {url!r}", "workday") from exc
    if parts.scheme.lower() != "https" or parts.netloc.lower() != host:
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
    rest = segs[1:]
    for seg in rest:
        plain = unquote(seg)
        if (not seg or plain in (".", "..") or any(c in plain for c in "/\\?#")
                or _CTRL_RE.search(plain) or any(c.isspace() for c in plain)):
            raise JDFetchError(f"unexpected path segment {seg!r} in {url!r}", "workday")
    path = "/" + "/".join(rest)
    if len(rest) < 2 or rest[0] != "job":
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
    try:
        parts = urlsplit(str(job.get("url") or ""))
    except ValueError:
        raise JDFetchError(f"no Greenhouse job id in {job.get('id')!r}", "greenhouse") from None
    gh = parse_qs(parts.query).get("gh_jid")
    if gh and gh[0].isdigit():
        return gh[0]
    m = re.search(r"/jobs/(\d+)", parts.path)
    if m:
        return m.group(1)
    raise JDFetchError(f"no Greenhouse job id in {job.get('id')!r}", "greenhouse")


def _greenhouse(company: dict, job: dict, http: HttpClient) -> str:
    slug = _slug(company, "greenhouse")
    data = http.get_json(gh_src.API.format(slug=slug) + f"/jobs/{_greenhouse_id(job)}")
    content = data.get("content") if isinstance(data, dict) else None
    if not isinstance(content, str):
        raise JDFetchError("Greenhouse response has no content", "greenhouse")
    return htmlmod.unescape(content)


def _lever(company: dict, job: dict, http: HttpClient) -> str:
    _slug(company, "lever")
    sid = source_id(job)
    if not re.fullmatch(r"[A-Za-z0-9\-]{1,100}", sid or ""):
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
    _slug(company, "ashby")
    wanted = {source_id(job)}
    try:
        url_id = ashby_src._id_from_url(str(job.get("url") or ""))
    except ValueError:
        url_id = None
    if url_id:
        wanted.add(url_id)
    data = http.get_json(ashby_src.board_url(company))
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise JDFetchError("unexpected Ashby response", "ashby")
    for raw in data["jobs"]:
        if not isinstance(raw, dict):
            continue
        rid = raw.get("id")
        if not rid and isinstance(raw.get("jobUrl"), str):
            try:
                rid = ashby_src._id_from_url(raw["jobUrl"])
            except ValueError:
                rid = None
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


_BOARD_HOSTS = {"boards.greenhouse.io": ("greenhouse", None),
                "job-boards.greenhouse.io": ("greenhouse", None),
                "jobs.lever.co": ("lever", None),
                "jobs.eu.lever.co": ("lever", "eu"),
                "jobs.ashbyhq.com": ("ashby", None)}


def board_from_url(url: Any) -> tuple[str, str, str | None] | None:
    """(platform, slug, lever region) for a job URL on a known job-board host,
    e.g. https://jobs.ashbyhq.com/<slug>/<id>; None otherwise."""
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").lower()
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https"):
        return None
    known = _BOARD_HOSTS.get(host)
    if known is None and host.endswith(".greenhouse.io"):
        known = ("greenhouse", None)
    if known is None:
        return None
    segs = [seg for seg in parts.path.split("/") if seg]
    if not segs or not _SLUG_RE.match(segs[0]):
        return None
    return known[0], segs[0], known[1]


def _resolve_auto(company: dict, job: dict) -> tuple[dict, str]:
    """platform: auto -> the board cached in state/resolved_sources.json (read
    only), else the board the job URL points to (known hosts only)."""
    cache = auto_src.load_cache()
    cached = cache.get(company.get("name")) if isinstance(cache, dict) else None
    cached = cached if isinstance(cached, dict) else {}
    platform = str(cached.get("platform") or "").lower()
    slug = cached.get("slug")
    region = None
    if platform not in ("greenhouse", "lever", "ashby") or not isinstance(slug, str) \
            or not _SLUG_RE.match(slug):
        found = board_from_url(job.get("url"))
        if not found:
            raise JDUnavailable(f"{company.get('name')}: board not resolved yet; paste the "
                                f"description", "auto")
        platform, slug, region = found
    resolved = dict(company, platform=platform, slug=slug)
    if region:
        resolved["region"] = region
    return resolved, platform
