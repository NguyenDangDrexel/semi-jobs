"""T5b, the website half of T5 (TRACKER_SPEC 5.5, 5.6, 5.7, 9 first run, 11):
Add manually, the CVs view, Settings (data folder, Pages URL, statuses,
stale_days, index rebuild, backup, CSV and .ics export, Import marks), the
first-run setup and tour, and the fixes from the T4 review.

Offline: the real index.html + app.js + tracker.js run in the small fake DOM
of tests/test_tracker_site.py with a scripted fetch (needs Node.js), and the
marks export cap is checked with apptracker.attention.parse_marks.
"""
from __future__ import annotations

import json

from tests.test_tracker_site import (JOBS_JS, TOKEN, TRACKER_JS, _code, _run_node,
                                     needs_node)

PAGES = "https://nguyendangdrexel.github.io/semi-jobs/"


def test_tracker_js_t5_static_rules():
    code = _code(TRACKER_JS)
    # the published site is only ever loaded through app.js (no token there)
    assert "loadJobsFrom(pagesAtLoad)" in code
    assert code.count(PAGES) == 1
    # every new route goes through the one api() wrapper
    for route in ('"/applications/manual"', '"/cvs"', '"/settings"', '"/backup"', '"/export/ics"',
                  '"/index/rebuild"', '"/marks/plan"', '"/marks/import"', '"/open-data-folder"',
                  '"/export/csv?include_jd="'):
        assert route in code, route
    assert "include_cv" not in code and "localStorage" not in code


# ---------------------------------------------------------------- pure helpers

PURE = r"""
const assert = require("assert");
const S = require(process.argv[2]);
const T = require(process.argv[3]);

// fields that changed since the last send (a retry after a half-failed save)
assert.strictEqual(T.changedFields({notes: "a", contact: "", follow_up: null, date_applied: "2026-12-01"},
                                   {notes: "a", contact: "", follow_up: null, date_applied: "2026-12-01"}), null);
assert.deepStrictEqual(T.changedFields({notes: "a", follow_up: "2026-12-30"}, {notes: "b", follow_up: ""}),
                       {notes: "b", follow_up: null});
assert.deepStrictEqual(T.changedFields(null, {contact: "Jane"}), {contact: "Jane"});
assert.strictEqual(T.changedFields({contact: null}, {contact: ""}), null);
assert.ok(T.sameJd({markdown: "x"}, {markdown: "x"}) && T.sameJd(null, null));
assert.ok(!T.sameJd({markdown: "x"}, {text: "x"}) && !T.sameJd({text: "x"}, null));

// statuses box
assert.deepStrictEqual(T.parseStatuses("Saved\n Applied \n\nPhone screen\r\nOffer"),
                       {list: ["Saved", "Applied", "Phone screen", "Offer"]});
assert.match(T.parseStatuses("Saved\nInterview").error, /Keep "Applied"/);
assert.match(T.parseStatuses("Saved\nApplied\nSaved").error, /listed twice/);
assert.match(T.parseStatuses("Saved\nApplied\n" + "x".repeat(41)).error, /too long/);
assert.match(T.parseStatuses("Saved\nApplied\nbad\u0007").error, /control/);

assert.strictEqual(T.marksPlanSummary({create: [1, 2], skip: [1], unknown: [1, 2, 3]}),
                   "2 new, 1 already tracked, 3 unknown");
assert.strictEqual(T.marksPlanSummary(null), "0 new, 0 already tracked, 0 unknown");
assert.strictEqual(T.pagesUrl("https://nguyendangdrexel.github.io/semi-jobs"), T.DEFAULT_PAGES_URL);
assert.strictEqual(T.pagesUrl(" https://a.example "), "https://a.example/");
// only origin + path are kept
assert.strictEqual(T.pagesUrl("https://A.Example/semi-jobs?x=1#top"), "");     // like the server: refused
const TRICKS = ["https://user:pw@evil.example/", "https://good.github.io@evil.example/",
                "https://evil.example\\@good.github.io/", "https://evil.example\\.good.github.io/",
                "https://:pw@evil.example/", "https://a.example/ x", "http://a.example/",
                "javascript:alert(1)", "https://", "https://localhost/", "//a.example/", "ftp://a.example/",
                "data:text/html,x", ""];
for (const bad of TRICKS) {
  assert.strictEqual(T.pagesUrl(bad), "", bad);
  assert.strictEqual(S.pagesDataUrl(bad, "jobs.json"), null, bad);
}
assert.strictEqual(S.pagesDataUrl(T.DEFAULT_PAGES_URL, "jobs.json"), T.DEFAULT_PAGES_URL + "data/jobs.json");
assert.strictEqual(S.pagesDataUrl("https://a.example/x", "jobs.json"), "https://a.example/x/data/jobs.json");
assert.strictEqual(S.pagesDataUrl("https://a.example/x/?q=1#f", "jobs.json"), null);
assert.strictEqual(T.plural(1, "application"), "1 application");
assert.strictEqual(T.plural(0, "job"), "0 jobs");
assert.strictEqual(T.plural(2, "match", "matches"), "2 matches");

// marks export: at most MAX_MARKS (the tracker refuses more), the most recent ones
const small = S.marksExport({saved: {a: "2026-01-01", b: "2026-03-01", c: true},
                             applied: {d: "2026-02-01"}}, new Date(0), 2);
assert.deepStrictEqual(Object.keys(small.marks), ["b", "d"]);
const many = {saved: {}, applied: {}};
for (let i = 0; i < S.MAX_MARKS + 5; i++) {
  many.saved["Co:" + String(i).padStart(6, "0")] = i < 5 ? true : "2026-12-01";
}
const big = S.marksExport(many, new Date(Date.UTC(2026, 11, 22)));
assert.strictEqual(S.MAX_MARKS, 20000);
assert.strictEqual(Object.keys(big.marks).length, 20000);
assert.ok(!("Co:000000" in big.marks) && "Co:000005" in big.marks);   // undated ones dropped first
assert.strictEqual(S.markEntries(many).length, 20005);
console.log(JSON.stringify(big));
"""


@needs_node
def test_t5_pure_helpers_and_marks_cap(tmp_path):
    out = _run_node(tmp_path, PURE).strip().splitlines()
    from apptracker import attention
    marks = attention.parse_marks(json.dumps(json.loads(out[-1])))   # accepted: not too many
    assert len(marks) == attention.MAX_MARKS


# ---------------------------------------------------------------- shared fake server

SERVER_JS = JOBS_JS + r"""
const assert = require("assert");
const {setup, makeEvent, allElements, settle} = require("./fakedom.js");
const tree = JSON.parse(require("fs").readFileSync(process.argv[4], "utf8"));
const TOKEN = process.argv[5];
const PAGES = "https://nguyendangdrexel.github.io/semi-jobs/";
const DEFAULT_FOLDER = "C:\\Users\\me\\Documents\\JobApplications";
const T_ISO = (() => { const d = new Date(); const p = (n) => String(n).padStart(2, "0");
  return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()); })();
const STATUSES = ["Saved", "Applied", "Assessment", "Interview", "Offer", "Rejected", "Withdrawn",
                  "No response"];
const view = (o) => Object.assign({
  id: "app-1", job_id: "Micron:1", source: "scraped",
  job_snapshot: {company: "Micron", title: "Etch Engineer", location: "Boise, ID", url: "https://example.com/x"},
  status: "Applied", status_history: [{status: "Applied", at: "2026-12-20T09:00:00", note: ""}],
  date_applied: "2026-12-20",
  jd: {file: "job_description.md", fetched_from: "workday", fetched_at: "2026-12-20T09:00:00", edited: false,
       missing: false},
  files: [], contact: "", follow_up: null, notes: "", snooze_until: null, posting_closed_on: null,
  job_links: [], created_at: "2026-12-20T09:00:00", updated_at: "2026-12-20T09:00:00", folder: "f",
  posting_closed: false, repost: [], cv: null, last_change: "2026-12-20T09:00:00"}, o);
const byText = (root, sel, text) => root.querySelectorAll(sel).find((e) => e.textContent === text);
const dialogs = (doc) => doc.querySelectorAll("dialog").filter((d) => d.hasAttribute("open"));
const top = (doc) => dialogs(doc).pop();
const json = (c) => (typeof c.body === "string" ? JSON.parse(c.body) : null);
const sent = (calls, method, url) => calls.filter((c) => c.method === method && c.url === url);
function fire(win, type) { for (const fn of (win.listeners[type] || [])) fn(); }
async function start(opts) {
  const env = setup(tree, Object.assign({tracker: {token: TOKEN, apiBase: "/api"},
    storage: {"semi-jobs:filters:v1": JSON.stringify({tab: "all"})}}, opts));
  const S = require(process.argv[2]);
  S.init();
  const T = require(process.argv[3]);
  assert.strictEqual(T.boot(S), true);
  await settle(80);
  return Object.assign(env, {S, T});
}
function tokenRule(calls) {
  for (const c of calls) {
    if (c.url.startsWith("/api/")) assert.strictEqual(c.headers["X-Tracker-Token"], TOKEN, c.url);
    else assert.ok(!("X-Tracker-Token" in c.headers), "token sent to " + c.url);
  }
}
"""


# ---------------------------------------------------------------- first run and tour

FIRST_RUN = SERVER_JS + r"""
const state = {needsSetup: true, posts: 0};
function respond(c) {
  const u = c.url;
  if (u === "data/jobs.json") return {body: JOBS};
  if (u === "data/status.json") return {body: STATUS};
  if (u === "/api/setup-state") {
    return {body: {configured: !state.needsSetup, needs_setup: state.needsSetup, setup_error: null,
                   data_folder: DEFAULT_FOLDER, default_data_folder: DEFAULT_FOLDER, pages_url: PAGES,
                   jobs_dir: "C:\\repo\\site\\data", jobs_loaded: true}};
  }
  if (u === "/api/settings" && c.method === "POST") {
    state.posts++;
    if (state.posts === 1) {
      return {status: 400, body: {error: "the data folder must not be inside a git checkout", code: "invalid"}};
    }
    state.needsSetup = false;
    return {body: {configured: true, setup_error: null,
                   settings: {data_folder: json(c).data_folder, pages_url: json(c).pages_url}}};
  }
  if (u === "/api/applications" && c.method === "GET") {
    if (state.needsSetup) return {status: 409, body: {error: "setup required", code: "setup_required"}};
    return {body: {applications: [], counts: {}, statuses: STATUSES, jobs_loaded: true}};
  }
  if (u === "/api/attention") return {body: {items: []}};
  return {status: 500, text: "Internal Server Error"};
}
(async () => {
  const {doc, calls} = await start({respond});
  // setup needed: a notice with a button, the first-run dialog is open
  const notice = doc.querySelector(".tr-setup");
  assert.ok(!notice.hidden && byText(notice, "button", "Set up the tracker"));
  let dlg = top(doc);
  assert.ok(dlg && dlg.classList.contains("tr-firstrun"));
  assert.strictEqual(dlg.querySelector("h2").textContent, "Welcome: set up the tracker");
  assert.strictEqual(doc.getElementById("tr-fr-folder").value, DEFAULT_FOLDER);       // default shown
  assert.strictEqual(doc.getElementById("tr-fr-pages").value, PAGES);                // to confirm
  assert.ok(dlg.textContent.includes("Suggested: " + DEFAULT_FOLDER));
  assert.ok(doc.querySelectorAll("#jobs-body select.tr-status").every((s) => s.disabled));
  // the server refuses the first folder: its message is shown, the dialog stays
  doc.getElementById("tr-fr-folder").value = "C:\\repo\\inside";
  byText(dlg, "button", "Save and continue").click();
  await settle(40);
  assert.ok(top(doc) === dlg);
  assert.match(dlg.querySelectorAll(".tr-error").filter((e) => !e.hidden).map((e) => e.textContent).join(" "),
               /must not be inside a git checkout/);
  // an invalid Pages address is caught in the page
  doc.getElementById("tr-fr-folder").value = "D:\\JobApplications";
  doc.getElementById("tr-fr-pages").value = "http://insecure.example/";
  byText(dlg, "button", "Save and continue").click();
  await settle(20);
  assert.strictEqual(state.posts, 1);
  assert.match(dlg.textContent, /Use a plain https:\/\/ address/);
  doc.getElementById("tr-fr-pages").value = "https://nguyendangdrexel.github.io/semi-jobs";
  byText(dlg, "button", "Save and continue").click();
  await settle(80);
  const post = sent(calls, "POST", "/api/settings").pop();
  assert.deepStrictEqual(json(post), {data_folder: "D:\\JobApplications", pages_url: PAGES});
  // set up: the notice is gone, the jobs can be tracked, the one-screen tour shows
  assert.ok(notice.hidden);
  assert.ok(doc.querySelectorAll("#jobs-body select.tr-status").every((s) => !s.disabled));
  dlg = top(doc);
  assert.ok(dlg && dlg.classList.contains("tr-tour"));
  assert.ok(dlg.querySelectorAll(".tr-tour-list li").length >= 5);
  byText(dlg, "button", "Got it").click();
  assert.strictEqual(dialogs(doc).length, 0);
  assert.ok(!doc.querySelector(".tr-toasts").textContent.includes("Reload the page"));   // address kept
  tokenRule(calls);
  console.log("OK");
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_node
def test_first_run_asks_for_the_folder_and_pages_url_then_shows_the_tour(tmp_path):
    assert _run_node(tmp_path, FIRST_RUN, TOKEN).strip().endswith("OK")


# ---------------------------------------------------------------- settings, import marks, CVs

SETTINGS = SERVER_JS + r"""
const state = {folder: DEFAULT_FOLDER, statuses: STATUSES.slice(), stale: 21, refuse: null, apps: [view()]};
const settingsView = () => ({configured: true, setup_error: null,
  settings: {data_folder: state.folder, pages_url: PAGES, statuses: state.statuses, stale_days: state.stale,
             jobs_data_dir: null, cv_names: {}},
  data_folder_override: false, default_data_folder: DEFAULT_FOLDER, jobs_dir: "C:\\repo\\site\\data",
  jobs_loaded: true, jobs_count: 4, closed_count: 1, index_mode: "fts5"});
const MARKS = {version: 1, marks: {"KLA:2": {saved: "2026-12-20", applied: false},
  "Cerebras:3": {saved: false, applied: "2026-12-21"}, "Micron:1": {saved: true, applied: true},
  "Gone:9": {saved: true, applied: false}}};
const SHA = "a".repeat(64);
function respond(c) {
  const u = c.url;
  const b = json(c);
  if (u === "data/jobs.json") return {body: JOBS};
  if (u === "data/status.json") return {body: STATUS};
  if (u === PAGES + "data/jobs.json") {
    return {body: {generated_at: "2026-12-22T12:00:00Z", jobs: JOBS.jobs.slice(0, 2)}};
  }
  if (u === "/api/setup-state") {
    return {body: {configured: true, needs_setup: false, data_folder: state.folder,
                   default_data_folder: DEFAULT_FOLDER, pages_url: PAGES, jobs_loaded: true}};
  }
  if (u === "/api/applications" && c.method === "GET") {
    return {body: {applications: state.apps, counts: {}, statuses: state.statuses, jobs_loaded: true}};
  }
  if (u === "/api/attention") return {body: {items: []}};
  if (u === "/api/settings" && c.method === "GET") return {body: settingsView()};
  if (u === "/api/settings" && c.method === "PUT") {
    if (b.data_folder && state.refuse) return state.refuse;
    if (b.data_folder) state.folder = b.data_folder;
    if (b.statuses) state.statuses = b.statuses;
    if (b.stale_days) state.stale = b.stale_days;
    return {body: settingsView()};
  }
  if (u === "/api/index/rebuild") return {body: {counts: {added: 1, updated: 0, removed: 0, unchanged: 3, errors: 0}}};
  if (u === "/api/backup") {
    return {body: {file: "backup-20261222-1000.zip", path: "D:\\JobApplications\\backups\\backup-20261222-1000.zip",
                   size: 2048, kept: ["a.zip", "backup-20261222-1000.zip"], deleted: []}};
  }
  if (u.startsWith("/api/export/csv?")) return {bytes: "\ufeffid,company\n"};
  if (u === "/api/export/ics") return {body: {file: "calendar.ics", path: "D:\\JobApplications\\calendar.ics", events: 2}};
  if (u === "/api/marks/plan") {
    return {body: {create: [{job_id: "Cerebras:3", status: "Applied", date: "2026-12-21", company: "Cerebras",
                             title: "Thermal <b>Engineer</b>"},
                            {job_id: "KLA:2", status: "Saved", date: "2026-12-20", company: "KLA", title: "Intern"}],
                   skip: [{job_id: "Micron:1", app_id: "app-1", reason: "already tracked (Applied)"}],
                   unknown: ["Gone:9"], jobs_loaded: true}};
  }
  if (u === "/api/marks/import") {
    state.apps = state.apps.concat([view({id: "app-2", job_id: "Cerebras:3"}), view({id: "app-3", job_id: "KLA:2",
                                                                                     status: "Saved"})]);
    return {body: {created: [{job_id: "Cerebras:3"}, {job_id: "KLA:2"}], skipped: [{job_id: "Micron:1"}],
                   unknown: ["Gone:9"]}};
  }
  if (u === "/api/cvs") {
    return {body: {cvs: [{sha256: SHA, name: null, display_name: "cv.pdf", first_used: "2026-12-01",
      last_used: "2026-12-20", count: 2, preview: {app_id: "app-1", file: "cv - cv.pdf"},
      uses: [{app_id: "app-1", file: "cv - cv.pdf", original_name: "cv.pdf", kind: "cv", company: "Micron",
              title: "Etch Engineer"},
             {app_id: "app-9", file: "cv - cv.pdf", original_name: "cv.pdf", kind: "cv", company: "<b>KLA</b>",
              title: "Intern"}]}]}};
  }
  if (u === "/api/cvs/" + SHA + "/name") return {body: {sha256: SHA, name: b.name || null}};
  if (u === "/api/applications/app-1/files/cv%20-%20cv.pdf") return {bytes: "%PDF-1.4 x"};
  return {status: 500, text: "Internal Server Error"};
}
(async () => {
  const {doc, calls, win, S, T} = await start({respond});
  assert.strictEqual(dialogs(doc).length, 0);                       // configured: no first run
  // the nav has the new views; hash navigation focuses the view heading (T4 review, minor 3)
  for (const label of ["Jobs", "My applications", "CVs", "Settings"]) {
    assert.ok(doc.querySelectorAll("nav.tr-nav button").find((b) => b.textContent.startsWith(label)), label);
  }
  win.location.hash = "#tracker/settings";
  fire(win, "hashchange");
  await settle(60);
  const sec = doc.getElementById("tr-settings");
  assert.ok(!sec.hidden && doc.getElementById("results-panel").hidden);
  assert.strictEqual(doc.activeElement, doc.getElementById("tr-settings-h"));
  assert.strictEqual(doc.getElementById("tr-set-folder").value, DEFAULT_FOLDER);
  assert.strictEqual(doc.getElementById("tr-set-pages").value, PAGES);
  assert.strictEqual(doc.getElementById("tr-set-statuses").value, STATUSES.join("\n"));
  assert.strictEqual(doc.getElementById("tr-set-stale").value, "21");

  // data folder: refused with the server's reason; then paths too long; then switched
  state.refuse = {status: 400, body: {error: "the data folder must not be inside a git checkout", code: "invalid"}};
  doc.getElementById("tr-set-folder").value = "C:\\repo\\data";
  byText(sec, "button", "Save folder").click();
  await settle(20);
  byText(top(doc), "button", "Use this folder").click();
  await settle(40);
  assert.match(doc.getElementById("tr-set-folder-msg").textContent, /must not be inside a git checkout/);
  assert.ok(doc.getElementById("tr-set-folder-msg").classList.contains("tr-error"));
  state.refuse = {status: 400, body: {error: "names too long", code: "paths_too_long", count: 3,
                                      longest: "D:\\x\\applications\\y"}};
  byText(sec, "button", "Save folder").click();
  await settle(20);
  byText(top(doc), "button", "Use this folder").click();
  await settle(40);
  assert.match(doc.getElementById("tr-set-folder-msg").textContent, /too long for Windows there \(3 of them/);
  state.refuse = null;
  doc.getElementById("tr-set-folder").value = "D:\\Jobs";
  doc.getElementById("tr-set-save-folder").focus();
  byText(sec, "button", "Save folder").click();
  await settle(20);
  byText(top(doc), "button", "Use this folder").click();
  await settle(80);
  assert.strictEqual(doc.activeElement, doc.getElementById("tr-set-save-folder"));
  assert.ok(doc.activeElement.isConnected);
  assert.deepStrictEqual(json(sent(calls, "PUT", "/api/settings").pop()), {data_folder: "D:\\Jobs"});
  assert.match(doc.getElementById("tr-set-folder-msg").textContent, /now uses D:\\Jobs/);

  // statuses: checked in the page first, then saved; stale_days is sent as a number
  const puts = () => sent(calls, "PUT", "/api/settings").length;
  let n = puts();
  doc.getElementById("tr-set-statuses").value = "Saved\nInterview";
  byText(sec, "button", "Save statuses").click();
  await settle(20);
  assert.strictEqual(puts(), n);
  assert.match(doc.getElementById("tr-set-st-msg").textContent, /Keep "Applied"/);
  doc.getElementById("tr-set-statuses").value = "Saved\nApplied\nPhone screen\nInterview\nRejected";
  doc.getElementById("tr-set-save-statuses").focus();
  byText(sec, "button", "Save statuses").click();
  await settle(40);
  assert.strictEqual(doc.activeElement, doc.getElementById("tr-set-save-statuses"));
  assert.deepStrictEqual(json(sent(calls, "PUT", "/api/settings").pop()),
                         {statuses: ["Saved", "Applied", "Phone screen", "Interview", "Rejected"]});
  assert.ok(doc.getElementById("tr-f-status").options.some((o) => o.value === "Phone screen"));
  doc.getElementById("tr-set-stale").value = "14";
  doc.getElementById("tr-set-save-stale").focus();
  byText(sec, "button", "Save days").click();
  await settle(40);
  assert.strictEqual(doc.activeElement, doc.getElementById("tr-set-save-stale"));      // focus kept
  assert.ok(doc.activeElement.isConnected);
  assert.deepStrictEqual(json(sent(calls, "PUT", "/api/settings").pop()), {stale_days: 14});
  n = puts();
  doc.getElementById("tr-set-stale").value = "2.5";
  byText(sec, "button", "Save days").click();
  await settle(20);
  assert.strictEqual(puts(), n);

  // rebuild, backup (where the zip went), CSV with the JD option, calendar
  byText(sec, "button", "Rebuild search index").click();
  await settle(30);
  assert.match(doc.getElementById("tr-set-idx-msg").textContent, /rebuilt \(added 1/);
  byText(sec, "button", "Back up now").click();
  await settle(30);
  assert.match(doc.getElementById("tr-set-bk-msg").textContent,
               /Saved D:\\JobApplications\\backups\\backup-20261222-1000\.zip \(2 KB\)\. Keeping the newest 2/);
  let blob = null;
  const orig = URL.createObjectURL;
  URL.createObjectURL = (x) => { blob = x; return "blob:fake"; };
  doc.getElementById("tr-set-csv-jd").checked = true;
  byText(sec, "button", "Download CSV").click();
  await settle(30);
  URL.createObjectURL = orig;
  const csvCall = calls.find((c) => c.url.startsWith("/api/export/csv"));
  assert.strictEqual(csvCall.url, "/api/export/csv?include_jd=1");
  assert.strictEqual(csvCall.headers["X-Tracker-Token"], TOKEN);
  assert.ok(blob && (await blob.text()).includes("id,company"));
  assert.match(doc.getElementById("tr-set-csv-msg").textContent, /job-applications-\d{4}-\d\d-\d\d\.csv/);
  byText(sec, "button", "Export calendar (.ics)").click();
  await settle(30);
  assert.match(doc.getElementById("tr-set-ics-msg").textContent, /Wrote 2 events .*calendar\.ics/);

  // Load from my published site: through app.js, no token, the jobs list is replaced in this tab
  byText(sec, "button", "Load from my published site").click();
  await settle(60);
  const pagesCall = calls.find((c) => c.url === PAGES + "data/jobs.json");
  assert.ok(pagesCall && !("X-Tracker-Token" in pagesCall.headers));
  assert.match(doc.getElementById("tr-set-load-msg").textContent, /Showing 2 jobs from your published site/);
  assert.strictEqual(doc.querySelectorAll("#jobs-body tr").length, 2);

  // Import marks: preview "N new, M already tracked, K unknown", then import
  const pick = doc.getElementById("tr-set-marks");
  pick.files = [new File([JSON.stringify(MARKS)], "semi-jobs-marks.json", {type: "application/json"})];
  pick.dispatchEvent(makeEvent("change"));
  await settle(60);
  assert.deepStrictEqual(json(sent(calls, "POST", "/api/marks/plan")[0]), MARKS);
  assert.ok(sec.textContent.includes("semi-jobs-marks.json: 2 new, 1 already tracked, 1 unknown."));
  assert.ok(sec.textContent.includes("Applied 2026-12-21 · Cerebras · Thermal <b>Engineer</b>"));
  assert.ok(!allElements(sec).some((e) => e.localName === "b"));
  assert.ok(!calls.some((c) => c.url === "/api/marks/import"), "nothing saved before the click");
  // which ids are skipped or unknown, not only how many
  assert.ok(sec.textContent.includes("Already tracked, left as they are (1)"));
  assert.ok(sec.textContent.includes("Micron:1 (already tracked (Applied))"));
  assert.ok(sec.textContent.includes("Unknown, not imported (1)"));
  assert.ok(sec.querySelectorAll(".tr-id-list li").some((li) => li.textContent === "Gone:9"));
  byText(sec, "button", "Import 2 applications").click();
  await settle(80);
  assert.deepStrictEqual(json(sent(calls, "POST", "/api/marks/import")[0]), MARKS);
  assert.ok(sec.textContent.includes("Imported: 2 added, 1 already tracked, 1 unknown."));
  // a file that is not a marks file never reaches the server
  const plans = sent(calls, "POST", "/api/marks/plan").length;
  pick.files = [new File(["not json"], "x.json")];
  pick.dispatchEvent(makeEvent("change"));
  await settle(30);
  pick.files = [new File([JSON.stringify([1, 2])], "y.json")];
  pick.dispatchEvent(makeEvent("change"));
  await settle(30);
  assert.strictEqual(sent(calls, "POST", "/api/marks/plan").length, plans);
  assert.ok(sec.textContent.includes("That is not a file from \"Export my marks\"."));

  // CVs view: one row per CV, rename, preview from a Blob
  T.navigate("cvs");
  await settle(60);
  const cvs = doc.getElementById("tr-cvs");
  assert.ok(!cvs.hidden);
  assert.strictEqual(doc.activeElement, doc.getElementById("tr-cvs-h"));
  const rows = cvs.querySelectorAll("tbody tr");
  assert.strictEqual(rows.length, 1);
  assert.ok(rows[0].textContent.includes("2 applications"));
  assert.deepStrictEqual(rows[0].querySelectorAll("a").map((a) => a.getAttribute("href")),
                         ["#tracker/application/app-1", "#tracker/application/app-9"]);
  assert.ok(rows[0].textContent.includes("<b>KLA</b> · Intern"));
  const nameIn = rows[0].querySelector("input");
  nameIn.value = "  CV v3 – packaging ";
  byText(rows[0], "button", "Save name").click();
  await settle(50);
  assert.deepStrictEqual(json(sent(calls, "PUT", "/api/cvs/" + SHA + "/name")[0]), {name: "CV v3 – packaging"});
  const row = cvs.querySelector("tbody tr");
  row.querySelector("td.tr-cv-file").click();                       // clicking the row previews it
  await settle(50);
  const pdf = calls.find((c) => c.url === "/api/applications/app-1/files/cv%20-%20cv.pdf");
  assert.ok(pdf && pdf.headers["X-Tracker-Token"] === TOKEN);
  assert.ok(cvs.querySelector("iframe.tr-pdf").getAttribute("src").startsWith("blob:"));
  assert.ok(cvs.querySelector("tbody tr").classList.contains("is-selected"));
  tokenRule(calls);
  assert.deepStrictEqual(doc.inlineHandlers, []);
  assert.deepStrictEqual(doc.inlineStyles, []);
  console.log("OK");
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_node
def test_settings_import_marks_and_cvs_views(tmp_path):
    assert _run_node(tmp_path, SETTINGS, TOKEN).strip().endswith("OK")


# ---------------------------------------------------------------- Add manually and the T4 review fixes

MANUAL = SERVER_JS + r"""
const state = {uploadsFail: 1, apps: [view()]};
const PREVIEW_MD = "## Role\n\nThermal work";
let created = null;
function respond(c) {
  const u = c.url;
  const b = json(c);
  if (u === "data/jobs.json") return {body: JOBS};
  if (u === "data/status.json") return {body: STATUS};
  if (u === "/api/setup-state") return {body: {configured: true, needs_setup: false, pages_url: PAGES}};
  if (u === "/api/applications" && c.method === "GET") {
    return {body: {applications: state.apps, counts: {}, statuses: STATUSES, jobs_loaded: true}};
  }
  if (u === "/api/attention") return {body: {items: []}};
  if (u === "/api/applications/manual") {
    created = view({id: "man-1", job_id: null, source: "manual", status: b.status,
                    job_snapshot: {company: b.company, title: b.title, url: b.url || null, location: b.location || null},
                    jd: {missing: !b.jd}});
    return {status: 201, body: {application: created, jd: b.jd ? {ok: true, source: "pasted"} : null}};
  }
  if (u === "/api/applications" && c.method === "POST") {
    created = view({id: "app-new", job_id: b.job_id, status: b.status});
    return {status: 201, body: {application: created, jd: null}};
  }
  if (u === "/api/jd/preview") return {body: {ok: true, source: "greenhouse", markdown: PREVIEW_MD, text: "x"}};
  if (u === "/api/cv/check") return {body: {sha256: "b".repeat(64), size: 9, duplicate: {count: 2, name: "CV v3",
                                       message: "Same CV as used for 2 other applications (CV v3)", uses: []}}};
  if (u.endsWith("/files") && c.method === "POST") {
    if (state.uploadsFail > 0) { state.uploadsFail--; return {status: 500, text: "Internal Server Error"}; }
    return {status: 201, body: {file: "cv - cv.pdf", sha256: "b".repeat(64), duplicate: null,
                                cv_text: {indexed: false, note: "could not read the PDF - its text is not searchable"},
                                application: created}};
  }
  if (c.method === "PATCH") return {body: {application: Object.assign({}, created, b)}};
  if (c.method === "PUT" && u.endsWith("/jd")) return {body: {application: created}};
  if (u === "/api/applications/man-1" && c.method === "GET") {
    return {body: Object.assign({}, created, {jd_markdown: "x", jd_text: "x", jd_html_saved: false})};
  }
  if (u === "/api/applications/app-1" && c.method === "GET") {
    return {body: Object.assign(view(), {jd_markdown: "Etch process work", jd_text: "x", jd_html_saved: false})};
  }
  if (u.startsWith("/api/search?")) return {body: {query: "etch", mode: "fts5", results: [{id: "app-1", fields: ["jd"],
                                                                                         snippets: []}]}};
  return {status: 500, text: "Internal Server Error"};
}
const pdf = () => new File(["%PDF-1.4\n"], "cv.pdf", {type: "application/pdf"});
const drop = (dlg, files) => dlg.dispatchEvent(makeEvent("drop", {dataTransfer: {types: ["Files"], files}}));
const ctrlEnter = (dlg) => dlg.dispatchEvent(makeEvent("keydown", {key: "Enter", ctrlKey: true}));
(async () => {
  const {doc, calls, win, S, T} = await start({respond});

  // ---- Add manually
  T.navigate("applications");
  await settle(30);
  byText(doc.getElementById("tr-apps"), "button", "Add manually…").click();
  let dlg = top(doc);
  assert.ok(dlg.classList.contains("tr-manual"));
  assert.strictEqual(doc.activeElement, doc.getElementById("tr-mn-company"));
  assert.strictEqual(doc.getElementById("tr-mn-status").value, "Applied");
  assert.strictEqual(doc.getElementById("tr-mn-date").value, T_ISO);
  ctrlEnter(dlg);
  await settle(20);
  assert.match(dlg.textContent, /Enter the company\./);
  doc.getElementById("tr-mn-company").value = "Etched";
  doc.getElementById("tr-mn-title").value = "Thermal Engineer";
  doc.getElementById("tr-mn-url").value = "javascript:alert(1)";
  ctrlEnter(dlg);
  await settle(20);
  assert.match(dlg.textContent, /must start with http/);
  assert.ok(!calls.some((c) => c.url === "/api/applications/manual"));
  doc.getElementById("tr-mn-url").value = "https://jobs.example.com/etched/42";
  doc.getElementById("tr-mn-location").value = "San Jose, CA";
  doc.getElementById("tr-mn-jd").value = "Pasted <b>JD</b>";
  doc.getElementById("tr-mn-notes").value = "first";
  drop(dlg, [pdf()]);
  await settle(40);
  assert.match(dlg.textContent, /Same CV as used for 2 other applications \(CV v3\)/);
  // the record is created, the upload fails: say so; Save again sends only what changed
  byText(dlg, "button", "Save").click();
  await settle(60);
  const man = sent(calls, "POST", "/api/applications/manual");
  assert.strictEqual(man.length, 1);
  assert.deepStrictEqual(json(man[0]), {company: "Etched", title: "Thermal Engineer", status: "Applied",
    url: "https://jobs.example.com/etched/42", location: "San Jose, CA", jd: {text: "Pasted <b>JD</b>"},
    fields: {follow_up: null, contact: "", notes: "first", date_applied: T_ISO}});
  assert.match(dlg.textContent, /The application itself is saved; Save again to retry the rest\./);
  assert.ok(doc.getElementById("tr-mn-company").disabled);
  doc.getElementById("tr-mn-notes").value = "second";
  byText(dlg, "button", "Save").click();
  await settle(80);
  assert.strictEqual(sent(calls, "POST", "/api/applications/manual").length, 1);
  assert.deepStrictEqual(json(sent(calls, "PATCH", "/api/applications/man-1")[0]), {notes: "second"});
  assert.strictEqual(sent(calls, "PUT", "/api/applications/man-1/jd").length, 0);   // JD unchanged
  assert.strictEqual(sent(calls, "POST", "/api/applications/man-1/files").length, 2);
  assert.ok(!dlg.isConnected);
  assert.ok(doc.querySelector(".tr-toasts").textContent.includes("its text is not searchable"));
  assert.strictEqual(win.location.hash, "#tracker/application/man-1");             // opens the new record
  await settle(40);
  assert.ok(!doc.getElementById("tr-detail").hidden);

  // ---- Applied panel: "Paste a different one" left empty keeps the fetched JD (minor 4);
  //      a retry after a failed upload PATCHes the fields and PUTs a changed JD (minor 1)
  T.navigate("jobs");
  await settle(20);
  state.uploadsFail = 1;
  const sel = doc.querySelectorAll("#jobs-body tr").find((r) => r.getAttribute("data-id") === "Cerebras:3")
    .querySelector("select.tr-status");
  sel.value = "Applied";
  sel.dispatchEvent(makeEvent("change"));
  await settle(50);
  dlg = top(doc);
  byText(dlg, "button", "Paste a different one").click();
  assert.ok(dlg.textContent.includes("Leave this empty to keep the fetched job description."));
  drop(dlg, [pdf()]);
  await settle(40);
  ctrlEnter(dlg);
  await settle(60);
  let create = sent(calls, "POST", "/api/applications").pop();
  assert.deepStrictEqual(json(create).jd, {markdown: PREVIEW_MD});
  assert.match(dlg.textContent, /Save again to retry the rest/);
  doc.getElementById("tr-ap-notes").value = "Referred";
  doc.getElementById("tr-applied-jd-paste").value = "A better copy";
  doc.getElementById("tr-applied-jd-paste").dispatchEvent(makeEvent("input"));
  ctrlEnter(dlg);
  await settle(80);
  assert.strictEqual(sent(calls, "POST", "/api/applications").length, 1);
  assert.deepStrictEqual(json(sent(calls, "PATCH", "/api/applications/app-new")[0]), {notes: "Referred"});
  assert.deepStrictEqual(json(sent(calls, "PUT", "/api/applications/app-new/jd")[0]), {text: "A better copy"});
  assert.strictEqual(sent(calls, "POST", "/api/applications/app-new/files").length, 2);
  assert.ok(!dlg.isConnected);

  // ---- Add file asks before closing with files pending (minor 5)
  win.location.hash = "#tracker/application/app-1";
  fire(win, "hashchange");
  await settle(60);
  assert.strictEqual(doc.activeElement, doc.querySelector("#tr-detail h2"));     // minor 3, detail
  byText(doc.getElementById("tr-detail"), ".tr-actions button", "Add file").click();
  dlg = top(doc);
  drop(dlg, [pdf()]);
  await settle(30);
  byText(dlg, "button", "Cancel").click();
  await settle(20);
  let ask = top(doc);
  assert.ok(ask.classList.contains("tr-confirm") && dlg.hasAttribute("open"));
  byText(ask, "button", "Cancel").click();
  await settle(20);
  assert.ok(dlg.isConnected && dlg.hasAttribute("open"));
  byText(dlg, "button", "Cancel").click();
  await settle(20);
  byText(top(doc), "button", "Close without saving").click();
  await settle(20);
  assert.strictEqual(dialogs(doc).length, 0);
  // an empty Add file closes without asking
  byText(doc.getElementById("tr-detail"), ".tr-actions button", "Add file").click();
  byText(top(doc), "button", "Cancel").click();
  await settle(20);
  assert.strictEqual(dialogs(doc).length, 0);

  // the detail's Highlight box follows the current search text, and is empty without one
  const hlBox = () => doc.querySelector("#tr-detail .tr-jd input");
  T.navigate("applications");
  await settle(20);
  const q = doc.getElementById("tr-q");
  q.value = "etch";
  q.dispatchEvent(makeEvent("input"));
  await settle(400);
  T.navigate("app", "app-1");
  await settle(60);
  assert.strictEqual(hlBox().value, "etch");
  assert.deepStrictEqual(doc.querySelectorAll("#tr-detail .tr-jd mark").map((m) => m.textContent), ["Etch"]);
  T.navigate("applications");
  await settle(20);
  q.value = "";
  q.dispatchEvent(makeEvent("input"));
  T.navigate("app", "app-1");                 // before the search debounce runs
  await settle(60);
  assert.strictEqual(hlBox().value, "");
  assert.strictEqual(doc.querySelectorAll("#tr-detail .tr-jd mark").length, 0);
  tokenRule(calls);
  assert.deepStrictEqual(doc.inlineHandlers, []);
  assert.deepStrictEqual(doc.inlineStyles, []);
  console.log("OK");
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_node
def test_add_manually_and_the_save_retries(tmp_path):
    assert _run_node(tmp_path, MANUAL, TOKEN).strip().endswith("OK")


# ---------------------------------------------------------------- paging kept after a status change

PAGING = SERVER_JS + r"""
JOBS.jobs = [];
for (let i = 0; i < 250; i++) {
  JOBS.jobs.push(job({id: "Co:" + i, company: "Co", title: "Engineer " + i,
                      posted: "2026-12-" + String(1 + (i % 20)).padStart(2, "0")}));
}
const apps = [];
function respond(c) {
  const u = c.url;
  const b = json(c);
  if (u === "data/jobs.json") return {body: JOBS};
  if (u === "data/status.json") return {body: STATUS};
  if (u === "/api/setup-state") return {body: {configured: true, needs_setup: false}};
  if (u === "/api/applications" && c.method === "GET") {
    return {body: {applications: apps, counts: {}, statuses: STATUSES, jobs_loaded: true}};
  }
  if (u === "/api/attention") return {body: {items: []}};
  if (u === "/api/applications" && c.method === "POST") {
    return {status: 201, body: {application: view({id: "a-" + b.job_id, job_id: b.job_id, status: b.status,
                                                   date_applied: null}), jd: {ok: true}}};
  }
  const m = /^\/api\/applications\/([^/]+)\/status$/.exec(u);
  if (m) return {body: {application: view({id: decodeURIComponent(m[1]), job_id: "Co:7", status: b.status})}};
  return {status: 500, text: "Internal Server Error"};
}
(async () => {
  const {doc, calls, S} = await start({respond});
  S.updateFilters({tStatus: "none"});
  const rows = () => doc.querySelectorAll("#jobs-body tr");
  assert.strictEqual(rows().length, 100);
  doc.getElementById("more").click();
  assert.strictEqual(rows().length, 200);
  const sel = rows().find((r) => r.getAttribute("data-id") === "Co:7").querySelector("select.tr-status");
  sel.focus();
  sel.value = "Saved";
  sel.dispatchEvent(makeEvent("change"));
  await settle(60);
  // the saved job leaves this filtered list; the 200 rows shown so far stay shown
  assert.ok(!rows().some((r) => r.getAttribute("data-id") === "Co:7"));
  assert.strictEqual(rows().length, 200);
  // a row that stays listed keeps the focus on its status
  S.updateFilters({tStatus: "", tTrackedOnly: true});
  assert.strictEqual(rows().length, 1);
  const s2 = rows()[0].querySelector("select.tr-status");
  s2.focus();
  s2.value = "Rejected";
  s2.dispatchEvent(makeEvent("change"));
  await settle(60);
  assert.strictEqual(rows()[0].querySelector("select.tr-status").value, "Rejected");
  assert.strictEqual(doc.activeElement, rows()[0].querySelector("select.tr-status"));
  // untracked -> Interview is one call, with the interview time (T4 review, minor 2)
  S.updateFilters({tTrackedOnly: false});
  const s3 = rows().find((r) => r.getAttribute("data-id") === "Co:19").querySelector("select.tr-status");
  s3.value = "Interview";
  s3.dispatchEvent(makeEvent("change"));
  await settle(20);
  doc.getElementById("tr-iv-when").value = "2027-01-05T14:30";
  byText(top(doc), "button", "Set Interview").click();
  await settle(60);
  const post = json(sent(calls, "POST", "/api/applications").pop());
  assert.deepStrictEqual([post.job_id, post.status, post.interview_at, post.fetch_jd],
                         ["Co:19", "Interview", "2027-01-05T14:30", true]);
  assert.ok(!calls.some((c) => c.url.endsWith("/status") && c.url.includes("Co%3A19")));
  tokenRule(calls);
  console.log("OK");
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_node
def test_status_change_keeps_rows_and_focus_and_interview_is_one_call(tmp_path):
    assert _run_node(tmp_path, PAGING, TOKEN).strip().endswith("OK")


# ---------------------------------------------------------------- an unusable data folder

FIX_FOLDER = SERVER_JS + r"""
const state = {broken: true};
function respond(c) {
  const u = c.url;
  if (u === "data/jobs.json") return {body: JOBS};
  if (u === "data/status.json") return {body: STATUS};
  if (u === "/api/setup-state") {
    return {body: {configured: !state.broken, needs_setup: state.broken,
                   setup_error: state.broken ? "the folder D:\\Jobs does not exist" : null,
                   pages_url_error: state.broken ? "Pages URL cannot contain a user name or password" : null,
                   data_folder: "D:\\Jobs", default_data_folder: DEFAULT_FOLDER, pages_url: state.broken ? "" : PAGES}};
  }
  if (u === "/api/settings" && c.method === "GET") {
    return {body: {configured: true, setup_error: null, pages_url_error: "Pages URL must be an https:// address",
                   settings: {data_folder: "E:\\Jobs", pages_url: "", statuses: STATUSES, stale_days: 21, cv_names: {}},
                   jobs_loaded: true, jobs_count: 4, closed_count: 0, jobs_dir: "x", index_mode: "fts5"}};
  }
  if (u === "/api/settings" && c.method === "POST") {
    state.broken = false;
    return {body: {configured: true, setup_error: null, settings: {data_folder: json(c).data_folder,
                                                                   pages_url: json(c).pages_url}}};
  }
  if (u === "/api/applications") return {body: {applications: [], counts: {}, statuses: STATUSES, jobs_loaded: true}};
  if (u === "/api/attention") return {body: {items: []}};
  return {status: 500, text: "Internal Server Error"};
}
(async () => {
  const {doc, calls, T} = await start({respond});
  const notice = doc.querySelector(".tr-setup");
  assert.ok(byText(notice, "button", "Fix the data folder") && !byText(notice, "button", "Set up the tracker"));
  let dlg = top(doc);
  assert.strictEqual(dlg.querySelector("h2").textContent, "Fix the data folder");
  assert.ok(!dlg.textContent.includes("Welcome"));
  assert.ok(dlg.textContent.includes("the folder D:\\Jobs does not exist"));
  assert.strictEqual(doc.getElementById("tr-fr-folder").value, "D:\\Jobs");
  // a stored Pages URL the server ignored: shown at the address field, not as a folder error
  assert.match(doc.getElementById("tr-fr-pages-error").textContent, /cannot contain a user name or password/);
  assert.strictEqual(doc.getElementById("tr-fr-pages").value, PAGES);
  doc.getElementById("tr-fr-folder").value = "E:\\Jobs";
  doc.getElementById("tr-fr-pages").value = "https://other.example/jobs";              // corrected
  byText(dlg, "button", "Use this folder").click();
  await settle(80);
  assert.deepStrictEqual(json(sent(calls, "POST", "/api/settings")[0]),
                         {data_folder: "E:\\Jobs", pages_url: "https://other.example/jobs/"});
  assert.strictEqual(dialogs(doc).length, 0);                                          // no tour after a fix
  assert.ok(notice.hidden);
  assert.ok(doc.querySelector(".tr-toasts").textContent.includes("Reload the page to load from the new address"));
  T.navigate("settings");
  await settle(60);
  assert.match(doc.getElementById("tr-set-pages-error").textContent, /must be an https:\/\/ address/);
  assert.ok(!doc.querySelector("#tr-settings .tr-set").textContent.includes("must be an https"));   // not the folder section
  tokenRule(calls);
  console.log("OK");
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_node
def test_an_unusable_data_folder_is_fixed_without_the_welcome_or_the_tour(tmp_path):
    assert _run_node(tmp_path, FIX_FOLDER, TOKEN).strip().endswith("OK")


# ---------------------------------------------------------------- opening at #tracker/settings

LATE_STATE = SERVER_JS + r"""
function respond(c) {
  const u = c.url;
  if (u === "data/jobs.json") return {body: JOBS};
  if (u === "data/status.json") return {body: STATUS};
  if (u === "/api/setup-state") {
    // answers after /api/settings: the Load button must still end up enabled
    return new Promise((r) => setTimeout(() => r({body: {configured: true, needs_setup: false,
                                                         pages_url: PAGES}}), 60));
  }
  if (u === "/api/settings") {
    return {body: {configured: true, settings: {data_folder: DEFAULT_FOLDER, pages_url: PAGES, statuses: STATUSES,
                                                stale_days: 21, cv_names: {}},
                   jobs_loaded: true, jobs_count: 4, closed_count: 0, jobs_dir: "x", index_mode: "fts5"}};
  }
  if (u === "/api/applications") return {body: {applications: [], counts: {}, statuses: STATUSES, jobs_loaded: true}};
  if (u === "/api/attention") return {body: {items: []}};
  return {status: 500, text: "Internal Server Error"};
}
(async () => {
  const {doc} = await start({respond, hash: "#tracker/settings"});
  await settle(100);
  assert.ok(!doc.getElementById("tr-settings").hidden);
  assert.strictEqual(doc.getElementById("tr-set-load").disabled, false);
  console.log("OK");
  process.exit(0);
})().catch((e) => { console.error(e); process.exit(1); });
"""


@needs_node
def test_load_from_published_site_is_enabled_when_opening_at_settings(tmp_path):
    assert _run_node(tmp_path, LATE_STATE, TOKEN).strip().endswith("OK")


# ---------------------------------------------------------------- the page accepts what the server accepts

PAGES_CASES = [
    "", "   ", "https://nguyendangdrexel.github.io/semi-jobs", "https://nguyendangdrexel.github.io/semi-jobs/",
    " HTTPS://Good.Example.COM/a/b ", "https://a.example", "https://a.example.", "https://a.example:443/x",
    "https://a.example:8443/x", "https://a.example:0/", "https://a.example:65536/", "https://a.example:/x",
    "https://a.example:44:3/", "https://a.example:abc/", "https://user:pw@evil.example/",
    "https://good.github.io@evil.example/", "https://evil.example\\@good.github.io/", "https://:pw@evil.example/",
    "https://a.example/x?y=1", "https://a.example/#f", "https://a.example/a b", "https://a.example/\u0007",
    "http://a.example/", "ftp://a.example/", "javascript:alert(1)", "//a.example/", "https://", "https:///x",
    "https://localhost/", "https://[::1]/", "https://1.2.3.4/", "https://-bad.example/", "https://bad-.example/",
    "https://a..example/", "https://xn--bcher-kva.example/", "https://bücher.example/",
    "https://a.example/%41~._-/", "https://a.example/<x>/", "https://a.example/a'b", "https://a.example/a;b",
    "https://" + "a" * 64 + ".example/", "https://a.example/" + "x" * 2000, "https://a.example//x",
    "https:/a.example/", "https:\\\\a.example/", "https://a.example\t/",
]

PAGES_JS = r"""
const S = require(process.argv[2]);
const T = require(process.argv[3]);
const cases = JSON.parse(require("fs").readFileSync("cases.json", "utf8"));
console.log(JSON.stringify(cases.map((c) => [T.pagesUrl(c), S.pagesDataUrl(c, "jobs.json")])));
"""


@needs_node
def test_pages_url_rules_match_the_server(tmp_path):
    from apptracker import settings as st
    (tmp_path / "cases.json").write_text(json.dumps(PAGES_CASES), encoding="utf-8")
    page = json.loads(_run_node(tmp_path, PAGES_JS).strip().splitlines()[-1])
    for case, (url, data_url) in zip(PAGES_CASES, page):
        try:
            want = st.clean_pages_url(case)
        except st.SettingsError:
            want = ""
        assert url == want, (case, url, want)
        assert data_url == (want + "data/jobs.json" if want else None), case
