"""Static site (spec section 10): site/index.html, app.js, style.css.

Offline checks: the page wiring (every element app.js looks up exists, no
duplicate ids, no external resources), no HTML injection APIs in app.js,
the data contract with scraper/export.py, and -- when Node.js is on PATH --
a syntax check plus the pure filter / sort / URL helpers of app.js run on
a few sample jobs. Browser checks are manual (see README).
"""
import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from scraper import export

SITE = Path(__file__).resolve().parent.parent / "site"
HTML = (SITE / "index.html").read_text(encoding="utf-8")
JS = (SITE / "app.js").read_text(encoding="utf-8")
CSS = (SITE / "style.css").read_text(encoding="utf-8")
NODE = shutil.which("node")


class _Collect(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids: list[str] = []
        self.tags: list[tuple[str, dict]] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.tags.append((tag, a))
        if a.get("id"):
            self.ids.append(a["id"])


def _parsed() -> _Collect:
    p = _Collect()
    p.feed(HTML)
    return p


def test_html_links_assets_and_data():
    p = _parsed()
    scripts = [a for t, a in p.tags if t == "script"]
    assert [s.get("src") for s in scripts] == ["app.js"]
    assert "defer" in scripts[0]
    sheets = [a["href"] for t, a in p.tags if t == "link" and a.get("rel") == "stylesheet"]
    assert sheets == ["style.css"]
    hrefs = [a.get("href") for t, a in p.tags if t in ("a", "link")]
    assert "data/feed.xml" in hrefs
    assert any(t == "meta" and a.get("name") == "viewport" for t, a in p.tags)
    assert 'lang="en"' in HTML
    assert "data/jobs.json" in JS and "data/status.json" in JS


def test_no_external_resources():
    p = _parsed()
    for tag, a in p.tags:
        for attr in ("src", "href"):
            v = a.get(attr) or ""
            assert not re.match(r"(?i)(https?:)?//", v), f"external {attr} on <{tag}>: {v}"
    assert not re.search(r"(?i)@import|url\(\s*['\"]?(https?:)?//", CSS)
    for url in re.findall(r"fetch\(([^,)]+)", JS):
        assert url.strip() == "url", url        # only loadJson(url) fetches
    assert re.findall(r'_URL = "([^"]+)"', JS) == ["data/jobs.json", "data/status.json"]


def test_ids_unique_and_every_lookup_exists():
    p = _parsed()
    assert len(p.ids) == len(set(p.ids)), "duplicate ids in index.html"
    looked_up = set(re.findall(r'\$\("([\w-]+)"\)', JS))
    looked_up |= set(re.findall(r'getElementById\("([\w-]+)"\)', JS))
    looked_up |= {f"{prefix}{t}" for prefix in ("tab-", "count-") for t in ("fulltime", "intern", "all")}
    assert looked_up, "no element lookups found in app.js"
    missing = sorted(i for i in looked_up if i not in p.ids)
    assert not missing, f"app.js looks up ids missing from index.html: {missing}"


def test_tabs_and_filters_present():
    p = _parsed()
    tabs = [a for t, a in p.tags if a.get("role") == "tab"]
    assert [a.get("data-tab") for a in tabs] == ["fulltime", "intern", "all"]
    assert all(a.get("aria-controls") == "results-panel" for a in tabs)
    groups = [a.get("value") for t, a in p.tags if t == "input" and a.get("name") == "group"]
    assert groups == ["A", "B", "GE"]
    days = [a.get("value") for t, a in p.tags if t == "option" and a.get("value") in ("", "7", "30")]
    assert "7" in days and "30" in days
    # every form control has a label
    labelled = set(re.findall(r'<label for="([\w-]+)"', HTML))
    for tag, a in p.tags:
        if tag in ("select",) or (tag == "input" and a.get("type") == "search"):
            assert a.get("id") in labelled, f"<{tag} id={a.get('id')}> has no <label for>"


def test_no_html_injection_apis():
    for api in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                "new Function"):
        code = "\n".join(line for line in JS.splitlines() if not line.strip().startswith(("*", "//")))
        assert api not in code, f"app.js uses {api}"
    assert 'rel = "noopener"' in JS and 'target = "_blank"' in JS


def test_css_light_dark_and_focus():
    assert "prefers-color-scheme: dark" in CSS
    assert ":focus-visible" in CSS
    assert "@media (max-width" in CSS
    assert "[hidden]" in CSS


def test_data_contract_matches_export():
    """Fields app.js reads must be the ones export.py writes."""
    used_job = ("id", "company", "category", "title", "url", "location", "state",
                "location_uncertain", "type", "tags", "posted", "posted_label", "first_seen",
                "is_new")
    assert set(used_job) <= set(export.JOB_FIELDS)
    for f in used_job:
        assert re.search(rf"raw\.{f}\b", JS), f"app.js does not read job field {f}"
    used_status = ("name", "category", "platform", "manual", "careers_url", "source", "ok",
                   "error", "total", "us", "full_time", "interns", "other", "new",
                   "duration_s", "last_success", "last_run")
    assert set(used_status) <= set(export.STATUS_FIELDS)
    for f in used_status:
        assert re.search(rf"e\.{f}\b|entry\.{f}\b", JS), f"app.js does not read status field {f}"
    counts = export.counts([])
    assert set(counts) == {"total", "new", "new_grad", "by_type", "by_group"}
    assert set(counts["by_type"]) == {"Full-time", "Intern", "Other"}
    assert set(counts["by_group"]) == {"A", "B", "General engineering"}


# ---------------------------------------------------------------- Node.js

needs_node = pytest.mark.skipif(NODE is None, reason="Node.js not installed")


@needs_node
def test_app_js_syntax():
    r = subprocess.run([NODE, "--check", str(SITE / "app.js")], capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 0, r.stderr


NODE_TEST = r"""
const assert = require("assert");
const S = require(process.argv[2]);
const job = (o) => Object.assign({category: "chipmakers", url: "https://example.com/x",
  location: "", state: null, location_uncertain: false, type: "Full-time", tags: ["A"],
  posted: null, posted_label: "", first_seen: "2026-12-01", is_new: false}, o);
const raw = [
  job({id: "Micron:1", company: "Micron", title: "Etch Engineer", posted: "2026-12-20",
       is_new: true, state: "ID", location: "Boise, ID"}),
  job({id: "KLA:2", company: "KLA", title: "2027 Summer Internship", type: "Intern",
       tags: ["General engineering"], posted_label: "Posted 30+ Days Ago",
       location: "Remote", location_uncertain: true, category: "equipment_eda"}),
  job({id: "Cerebras:3", company: "Cerebras", title: "Thermal Engineer", type: "Other",
       tags: ["B"], posted: "2026-11-01", state: "CA", category: "startups"}),
  job({id: "Intel:4", company: "Intel", title: "Process Intern", type: "Intern",
       tags: ["A", "New grad"], first_seen: "2026-12-21", is_new: true, state: "TX",
       location: "Austin, TX"}),
  job({id: "Micron:5", company: "Micron", title: "Packaging Engineer", tags: ["B"],
       first_seen: "2026-10-01", state: "ID"}),
  null, "junk",
];
const jobs = S.prepareJobs(raw, S.dayNumber("2026-12-22T11:00:00Z"));
assert.strictEqual(jobs.length, 5);
const today = S.dayNumber("2026-12-22");
const ids = (r) => r.list.map((j) => j.id);
const run = (f, marks) => S.filterJobs(S.sortJobs(jobs, f.sort || "posted"),
  S.cleanFilters(Object.assign({tab: "all"}, f)), {today, marks: marks || {saved: {}, applied: {}}});

// posted sort: newest first (first_seen for new jobs without a date), 30+ then unknown last
assert.deepStrictEqual(ids(run({})), ["Intel:4", "Micron:1", "Cerebras:3", "KLA:2", "Micron:5"]);
assert.deepStrictEqual(ids(run({sort: "company"})),
  ["Cerebras:3", "Intel:4", "KLA:2", "Micron:1", "Micron:5"]);
assert.deepStrictEqual(ids(run({sort: "title"})),
  ["KLA:2", "Micron:1", "Micron:5", "Intel:4", "Cerebras:3"]);

// tabs: Other only under All; intern GE toggle
let r = run({});
assert.deepStrictEqual(r.counts, {fulltime: 2, intern: 2, all: 5});
assert.deepStrictEqual(ids(run({tab: "fulltime"})), ["Micron:1", "Micron:5"]);
assert.deepStrictEqual(ids(run({tab: "intern"})), ["Intel:4", "KLA:2"]);
r = run({tab: "intern", ge: false});
assert.deepStrictEqual(ids(r), ["Intel:4"]);
assert.strictEqual(r.counts.intern, 1);
assert.strictEqual(run({tab: "all", ge: false}).list.length, 5);

// filters
assert.deepStrictEqual(ids(run({days: "7"})), ["Intel:4", "Micron:1"]);
assert.deepStrictEqual(ids(run({days: "30"})), ["Intel:4", "Micron:1"]);
assert.deepStrictEqual(ids(run({newOnly: true})), ["Intel:4", "Micron:1"]);
assert.deepStrictEqual(ids(run({newGrad: true})), ["Intel:4"]);
assert.deepStrictEqual(ids(run({state: "none"})), ["KLA:2"]);
assert.deepStrictEqual(ids(run({state: "ca"})), ["Cerebras:3"]);
assert.deepStrictEqual(ids(run({groups: ["GE"]})), ["KLA:2"]);
assert.deepStrictEqual(ids(run({groups: ["B"]})), ["Cerebras:3", "Micron:5"]);
assert.deepStrictEqual(ids(run({category: "startups"})), ["Cerebras:3"]);
// a category that is in the data but not built in is kept, not reset
assert.strictEqual(S.cleanFilters({category: "photonics"}).category, "photonics");
const extra = S.prepareJobs([job({id: "P:1", company: "P", title: "T", category: "photonics"})], today);
assert.strictEqual(S.filterJobs(extra, S.cleanFilters({tab: "all", category: "photonics"}),
  {today}).list.length, 1);
assert.deepStrictEqual(ids(run({companies: ["KLA", "Intel"]})), ["Intel:4", "KLA:2"]);
assert.deepStrictEqual(ids(run({q: "  MICRON   etch "})), ["Micron:1"]);
assert.deepStrictEqual(ids(run({q: "texas"})), ["Intel:4"]);   // state name
assert.deepStrictEqual(ids(run({q: "remote"})), ["KLA:2"]);
assert.deepStrictEqual(ids(run({saved: true}, {saved: {"Cerebras:3": "x"}, applied: {}})),
  ["Cerebras:3"]);
assert.deepStrictEqual(ids(run({hideApplied: true}, {saved: {}, applied: {"Micron:1": "x"}})),
  ["Intel:4", "Cerebras:3", "KLA:2", "Micron:5"]);

// URL round trip; personal marks filters are not shared
const f = S.cleanFilters({tab: "intern", q: "etch", companies: ["A&B", "C,D"],
  groups: ["A", "GE", "bad"], state: "az", newOnly: true, newGrad: true, days: "30",
  ge: false, sort: "title", saved: true, hideApplied: true, category: "startups"});
const p = S.filtersToParams(f);
assert.ok(S.hasUrlFilters(p));
assert.ok(!p.has("saved") && !p.has("hideApplied"));
const back = S.paramsToFilters(new URLSearchParams(p.toString()));
assert.deepStrictEqual(back, Object.assign({}, f, {saved: false, hideApplied: false}));
assert.strictEqual(S.filtersToParams(S.cleanFilters({})).toString(), "");
assert.ok(!S.hasUrlFilters(new URLSearchParams("utm_source=x")));
const junk = S.cleanFilters({tab: "constructor", category: "bad value!", sort: "x", days: "5",
  state: "Texas", groups: "A", companies: [1, "", "KLA", "KLA"], q: 5});
assert.deepStrictEqual(junk, Object.assign({}, S.DEFAULTS, {groups: ["A"], companies: ["KLA"]}));
assert.deepStrictEqual(S.cleanFilters("bad"), S.cleanFilters({}));

// display helpers
assert.strictEqual(S.safeUrl("javascript:alert(1)"), null);
assert.strictEqual(S.safeUrl("data:text/html,x"), null);
assert.strictEqual(S.safeUrl(" https://example.com/a?b=1 "), "https://example.com/a?b=1");
const byId = Object.fromEntries(jobs.map((j) => [j.id, j]));
assert.strictEqual(S.postedInfo(byId["KLA:2"], today).text, "30+ days");
assert.strictEqual(S.postedInfo(byId["Micron:5"], today).text, "—");
assert.ok(S.postedInfo(byId["Intel:4"], today).text.startsWith("seen "));
assert.strictEqual(S.postedInfo(byId["Micron:1"], today).datetime, "2026-12-20");
assert.deepStrictEqual(S.parseLabel("Posted 30+ Days Ago"), {days: 30, plus: true});
assert.deepStrictEqual(S.parseLabel("Posted Yesterday"), {days: 1, plus: false});
assert.deepStrictEqual(S.parseLabel("Posted 3 Days Ago"), {days: 3, plus: false});
assert.strictEqual(S.parseLabel(""), null);
// a label with no ISO date still gets a date for sorting / "posted within"
const lab = S.prepareJobs([job({id: "x", company: "X", title: "T", posted_label: "Posted 2 Days Ago"})],
  S.dayNumber("2026-12-22"))[0];
assert.strictEqual(lab._day, today - 2);
assert.strictEqual(S.sourceText({platform: "auto", source: {resolved_platform: "greenhouse",
  resolved_slug: "cerebras"}}), "auto → greenhouse/cerebras");
assert.strictEqual(S.sourceText({platform: "workday", source: {site: ["Search", "UR"]}}),
  "workday · Search, UR");
const c = S.computeCounts(jobs);
assert.deepStrictEqual(c.by_type, {"Full-time": 2, "Intern": 2, "Other": 1});
assert.strictEqual(c.new_grad, 1);
console.log("OK");
"""


@needs_node
def test_app_js_logic(tmp_path):
    script = tmp_path / "site_logic_test.js"
    script.write_text(NODE_TEST, encoding="utf-8")
    r = subprocess.run([NODE, str(script), str(SITE / "app.js")], capture_output=True,
                       text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == "OK", r.stdout + r.stderr


@needs_node
def test_app_js_handles_10000_jobs_quickly(tmp_path):
    jobs = [{"id": f"C{i % 40}:{i}", "company": f"C{i % 40}", "category": "chipmakers",
             "title": f"Process Engineer {i}", "url": f"https://example.com/{i}",
             "location": "Boise, ID", "state": "ID", "location_uncertain": False,
             "type": ("Full-time", "Intern", "Other")[i % 3], "tags": ["A"],
             "posted": f"2026-{(i % 12) + 1:02d}-{(i % 28) + 1:02d}" if i % 5 else None,
             "posted_label": "Posted 30+ Days Ago" if i % 10 == 0 else "",
             "first_seen": "2026-12-01", "is_new": i % 7 == 0} for i in range(10000)]
    data = tmp_path / "jobs.json"
    data.write_text(json.dumps({"generated_at": "2026-12-22T11:00:00Z", "jobs": jobs}),
                    encoding="utf-8")
    script = tmp_path / "perf.js"
    script.write_text(r"""
const S = require(process.argv[2]);
const data = JSON.parse(require("fs").readFileSync(process.argv[3], "utf8"));
const t0 = Date.now();
const jobs = S.prepareJobs(data.jobs, S.dayNumber(data.generated_at));
const sorted = S.sortJobs(jobs, "posted");
let n = 0;
for (const q of ["", "process", "engineer 99", "zzz"]) {
  n += S.filterJobs(sorted, S.cleanFilters({q, tab: "all"}), {today: 20809}).list.length;
}
console.log(JSON.stringify({ms: Date.now() - t0, n, len: jobs.length}));
""", encoding="utf-8")
    r = subprocess.run([NODE, str(script), str(SITE / "app.js"), str(data)], capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["len"] == 10000
    assert out["n"] > 20000
    assert out["ms"] < 3000, out          # generous; typically well under 100 ms
