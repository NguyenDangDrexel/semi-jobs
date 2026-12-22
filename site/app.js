/* semi-jobs site script. Vanilla JS, no build step, no dependencies.
 *
 * Loads data/jobs.json and data/status.json (written by scraper/export.py)
 * and renders the job list, the filters and the source-status footer.
 * Every piece of data goes into the DOM through textContent, setAttribute
 * or element properties; innerHTML is never used.
 *
 * The pure helpers are exported when the file is loaded with Node's
 * require() (tests/test_site.py); in a browser init() runs on load.
 *
 * Tracker mode (TRACKER_SPEC 4): only when the local tracker server injected
 * window.TRACKER = {token, apiBase}. Then this file hides the per-browser
 * marks, loads tracker.js and lets it add a status column and filters
 * through attachTracker(). Without window.TRACKER nothing of that happens:
 * no extra script, no request beyond data/jobs.json and data/status.json.
 */
"use strict";

const SemiJobs = (() => {
  // ------------------------------------------------------------ constants
  const PAGE_SIZE = 100;          // rows rendered per "Show more"
  const DEBOUNCE_MS = 200;        // search box
  const STALE_HOURS = 48;         // warn when the data is older than this
  const FILTERS_KEY = "semi-jobs:filters:v1";
  const MARKS_KEY = "semi-jobs:marks:v1";
  const MARKS_VERSION = 1;        // format read by apptracker/attention.py parse_marks
  const MAX_MARKS = 20000;        // attention.MAX_MARKS: the tracker refuses bigger files
  const JOBS_URL = "data/jobs.json";
  const STATUS_URL = "data/status.json";
  const TRACKER_SCRIPT = "tracker.js";    // loaded only in tracker mode
  const UNTRACKED = "none";               // tracker status filter: jobs without a record
  const DAY_MS = 86400000;

  const FULL_TIME = "Full-time";
  const INTERN = "Intern";
  const GE = "General engineering";
  const NEW_GRAD = "New grad";

  const TAB_IDS = ["fulltime", "intern", "all"];
  const TAB_NOUN = {fulltime: ["full-time job", "full-time jobs"],
                    intern: ["internship", "internships"], all: ["job", "jobs"]};
  const GROUPS = {A: "A", B: "B", GE: GE};          // URL / storage code -> tag
  const TAG_INFO = {
    A: {text: "A", title: "Group A: Process / Device / MEMS", cls: "tag-a"},
    B: {text: "B", title: "Group B: Thermal / CFD / Packaging", cls: "tag-b"},
    [GE]: {text: "Gen. eng.",
           title: "General engineering: intern or new-grad posting outside groups A and B",
           cls: "tag-ge"},
    [NEW_GRAD]: {text: "New grad", title: "New-grad / early-career posting", cls: "tag-ng"},
  };
  const CATEGORIES = {
    chipmakers: "Chipmakers & foundries",
    equipment_eda: "Equipment & EDA",
    packaging_test: "Packaging & test (OSAT)",
    startups: "Startups",
  };
  const SORTS = ["posted", "company", "title"];
  const DAYS = ["", "7", "30"];
  const NO_STATE = "none";
  const STATE_NAMES = {
    AL: "Alabama", AK: "Alaska", AZ: "Arizona", AR: "Arkansas", CA: "California",
    CO: "Colorado", CT: "Connecticut", DE: "Delaware", DC: "District of Columbia",
    FL: "Florida", GA: "Georgia", HI: "Hawaii", ID: "Idaho", IL: "Illinois", IN: "Indiana",
    IA: "Iowa", KS: "Kansas", KY: "Kentucky", LA: "Louisiana", ME: "Maine", MD: "Maryland",
    MA: "Massachusetts", MI: "Michigan", MN: "Minnesota", MS: "Mississippi", MO: "Missouri",
    MT: "Montana", NE: "Nebraska", NV: "Nevada", NH: "New Hampshire", NJ: "New Jersey",
    NM: "New Mexico", NY: "New York", NC: "North Carolina", ND: "North Dakota", OH: "Ohio",
    OK: "Oklahoma", OR: "Oregon", PA: "Pennsylvania", RI: "Rhode Island",
    SC: "South Carolina", SD: "South Dakota", TN: "Tennessee", TX: "Texas", UT: "Utah",
    VT: "Vermont", VA: "Virginia", WA: "Washington", WV: "West Virginia", WI: "Wisconsin",
    WY: "Wyoming", PR: "Puerto Rico",
  };
  const DEFAULTS = Object.freeze({
    tab: "fulltime", q: "", companies: [], category: "", groups: [], state: "",
    newOnly: false, newGrad: false, days: "", ge: true, sort: "posted",
    saved: false, hideApplied: false,
    tStatus: "", tHideApplied: false, tTrackedOnly: false,
  });
  // Personal filters, kept in localStorage only (never in shareable links):
  // saved / hideApplied (public marks) and the tracker's tStatus /
  // tHideApplied / tTrackedOnly (used only in tracker mode).
  const PERSONAL_KEYS = ["saved", "hideApplied", "tStatus", "tHideApplied", "tTrackedOnly"];
  // Query-string keys. Saved-only / hide-applied are personal, so they live
  // in localStorage only and are not put in shareable links.
  const URL_KEYS = ["tab", "q", "company", "category", "group", "state", "new", "newgrad",
                    "days", "ge", "sort"];

  const has = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);
  const str = (v) => (v === null || v === undefined ? "" : String(v));
  const collator = new Intl.Collator(undefined, {sensitivity: "base", numeric: true});
  const numberFmt = new Intl.NumberFormat("en-US");
  const fmt = (n) => numberFmt.format(Number(n) || 0);
  const dayFmt = new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric",
                                                     timeZone: "UTC"});
  const dayYearFmt = new Intl.DateTimeFormat(undefined, {month: "short", day: "numeric",
                                                         year: "numeric", timeZone: "UTC"});

  // ------------------------------------------------------------ dates

  /** "YYYY-MM-DD" (or a longer ISO string) -> days since 1970-01-01, or null. */
  function dayNumber(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(str(iso));
    if (!m) return null;
    const t = Date.UTC(+m[1], +m[2] - 1, +m[3]);
    return Number.isFinite(t) ? Math.round(t / DAY_MS) : null;
  }

  /** The viewer's local calendar date as a day number. */
  function localDayNumber(date) {
    return Math.round(Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / DAY_MS);
  }

  function isoOfDay(n) {
    return new Date(n * DAY_MS).toISOString().slice(0, 10);
  }

  function formatDay(n, today) {
    const d = new Date(n * DAY_MS);
    const sameYear = d.getUTCFullYear() === new Date(today * DAY_MS).getUTCFullYear();
    return (sameYear ? dayFmt : dayYearFmt).format(d);
  }

  function ageText(days) {
    if (days <= 0) return "today";
    if (days === 1) return "yesterday";
    return days + " days ago";
  }

  /** Workday-style "Posted ..." label -> {days, plus}, or null. */
  function parseLabel(label) {
    const s = str(label).toLowerCase();
    if (!s) return null;
    if (s.includes("today")) return {days: 0, plus: false};
    if (s.includes("yesterday")) return {days: 1, plus: false};
    const m = /(\d+)\s*(\+?)\s*days?/.exec(s);
    return m ? {days: +m[1], plus: m[2] === "+"} : null;
  }

  // ------------------------------------------------------------ jobs

  /**
   * Copies the jobs.json records and adds the fields used for filtering and
   * sorting (prefixed with _). generatedDay is the day number of
   * jobs.json's generated_at, used for "Posted N Days Ago" labels.
   *   _day     posted date as a day number (null if unknown)
   *   _plus    true for "Posted 30+ Days Ago" with no date
   *   _seen    first_seen as a day number
   *   _recent  _day, else first_seen for jobs flagged new (null otherwise);
   *            used by "posted within" and the posted sort
   *   _rank    0 dated, 1 "30+ days", 2 unknown (unknown dates sort last)
   *   _hay     lower-case search text: title, company, location, state name
   */
  function prepareJobs(list, generatedDay) {
    const out = [];
    for (const raw of Array.isArray(list) ? list : []) {
      if (!raw || typeof raw !== "object") continue;
      const job = {
        id: str(raw.id), company: str(raw.company), category: str(raw.category),
        title: str(raw.title), url: str(raw.url), location: str(raw.location),
        state: str(raw.state).toUpperCase(), location_uncertain: raw.location_uncertain === true,
        type: str(raw.type), tags: Array.isArray(raw.tags) ? raw.tags.map(str) : [],
        posted: raw.posted ? str(raw.posted) : null, posted_label: str(raw.posted_label),
        first_seen: raw.first_seen ? str(raw.first_seen) : null, is_new: raw.is_new === true,
      };
      let day = dayNumber(job.posted);
      let plus = false;
      if (day === null) {
        const lab = parseLabel(job.posted_label);
        if (lab && lab.plus) plus = true;
        else if (lab && generatedDay !== null && generatedDay !== undefined) {
          day = generatedDay - lab.days;
        }
      }
      job._day = day;
      job._plus = plus;
      job._seen = dayNumber(job.first_seen);
      job._recent = day !== null ? day : (job.is_new && job._seen !== null ? job._seen : null);
      job._rank = job._recent !== null ? 0 : plus ? 1 : 2;
      job._hay = [job.title, job.company, job.location, STATE_NAMES[job.state] || ""]
        .join("\n").toLowerCase();
      out.push(job);
    }
    return out;
  }

  function byPosted(a, b) {
    return (a._rank - b._rank)
      || ((b._recent || 0) - (a._recent || 0))
      || collator.compare(a.company, b.company)
      || collator.compare(a.title, b.title)
      || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
  }
  const COMPARE = {
    posted: byPosted,
    company: (a, b) => collator.compare(a.company, b.company) || byPosted(a, b),
    title: (a, b) => collator.compare(a.title, b.title)
      || collator.compare(a.company, b.company) || byPosted(a, b),
  };

  /** New array sorted by "posted" (newest first, unknown last), "company" or "title". */
  function sortJobs(list, sort) {
    return list.slice().sort(COMPARE[sort] || byPosted);
  }

  /** True if the job belongs in the tab (Other types only appear under All). */
  function inTab(job, tab, showGeInterns) {
    if (tab === "fulltime") return job.type === FULL_TIME;
    if (tab === "intern") return job.type === INTERN && (showGeInterns || !job.tags.includes(GE));
    return true;
  }

  /** fn(job) -> bool for every filter except the tab and the intern GE toggle.
   *  ctx: {today, marks} on the public site; in tracker mode {trackerMode: true,
   *  track: {status(id) -> status | null, applied(id) -> bool}} instead of the
   *  public marks (track is missing until tracker.js has loaded). */
  function makeMatcher(f, ctx) {
    const terms = str(f.q).toLowerCase().split(/\s+/).filter(Boolean);
    const companies = f.companies && f.companies.length ? new Set(f.companies) : null;
    const tags = f.groups && f.groups.length ? f.groups.map((g) => GROUPS[g]).filter(Boolean) : null;
    const maxAge = f.days ? Number(f.days) : null;
    const today = ctx && ctx.today !== undefined ? ctx.today : localDayNumber(new Date());
    const marks = (ctx && ctx.marks) || {saved: {}, applied: {}};
    const trackerMode = Boolean(ctx && ctx.trackerMode);
    const track = trackerMode && ctx.track ? ctx.track : null;
    const useMarks = !trackerMode && (f.saved || f.hideApplied);
    const useTrack = track && (f.tStatus || f.tHideApplied || f.tTrackedOnly);
    return (job) => {
      if (companies && !companies.has(job.company)) return false;
      if (f.category && job.category !== f.category) return false;
      if (f.state && (f.state === NO_STATE ? job.state !== "" : job.state !== f.state)) return false;
      if (f.newOnly && !job.is_new) return false;
      if (f.newGrad && !job.tags.includes(NEW_GRAD)) return false;
      if (tags && !tags.some((t) => job.tags.includes(t))) return false;
      if (maxAge !== null && (job._recent === null || today - job._recent > maxAge)) return false;
      if (useMarks) {
        if (f.saved && !marks.saved[job.id]) return false;
        if (f.hideApplied && marks.applied[job.id]) return false;
      }
      if (useTrack) {
        const st = track.status(job.id) || null;
        if (f.tTrackedOnly && !st) return false;
        if (f.tStatus && (f.tStatus === UNTRACKED ? st !== null : st !== f.tStatus)) return false;
        if (f.tHideApplied && track.applied(job.id)) return false;
      }
      for (const t of terms) if (!job._hay.includes(t)) return false;
      return true;
    };
  }

  /** {list, counts} for jobs already in display order; counts are per tab. */
  function filterJobs(sorted, f, ctx) {
    const match = makeMatcher(f, ctx);
    const counts = {fulltime: 0, intern: 0, all: 0};
    const list = [];
    for (const job of sorted) {
      if (!match(job)) continue;
      counts.all++;
      if (inTab(job, "fulltime", f.ge)) counts.fulltime++;
      if (inTab(job, "intern", f.ge)) counts.intern++;
      if (inTab(job, f.tab, f.ge)) list.push(job);
    }
    return {list, counts};
  }

  /** Header totals, from the jobs when jobs.json has no counts. */
  function computeCounts(list) {
    const c = {total: 0, new: 0, new_grad: 0,
               by_type: {[FULL_TIME]: 0, [INTERN]: 0, Other: 0},
               by_group: {A: 0, B: 0, [GE]: 0}};
    for (const j of list) {
      c.total++;
      c.by_type[j.type] = (c.by_type[j.type] || 0) + 1;
      for (const t of j.tags) if (t !== NEW_GRAD) c.by_group[t] = (c.by_group[t] || 0) + 1;
      if (j.is_new) c.new++;
      if (j.tags.includes(NEW_GRAD)) c.new_grad++;
    }
    return c;
  }

  // ------------------------------------------------------------ filter state

  function strings(v) {
    const list = Array.isArray(v) ? v : (typeof v === "string" && v ? [v] : []);
    const out = [];
    for (const s of list) {
      if (typeof s === "string" && s && s.length <= 200 && !out.includes(s)) out.push(s);
    }
    return out;
  }

  /** A complete, valid filter object from anything (stored JSON, URL, patch). */
  function cleanFilters(raw) {
    const r = raw && typeof raw === "object" ? raw : {};
    const state = str(r.state).toUpperCase();
    const days = str(r.days);
    return {
      tab: TAB_IDS.includes(r.tab) ? r.tab : DEFAULTS.tab,
      q: typeof r.q === "string" ? r.q.slice(0, 200) : "",
      companies: strings(r.companies),
      // Any category id (the data may add new ones beyond CATEGORIES).
      category: typeof r.category === "string" && /^[\w-]{1,60}$/.test(r.category)
        ? r.category : "",
      groups: strings(r.groups).filter((g) => has(GROUPS, g)),
      state: state === NO_STATE.toUpperCase() ? NO_STATE : (/^[A-Z]{2}$/.test(state) ? state : ""),
      newOnly: r.newOnly === true,
      newGrad: r.newGrad === true,
      days: DAYS.includes(days) ? days : "",
      ge: r.ge !== false,
      sort: SORTS.includes(r.sort) ? r.sort : DEFAULTS.sort,
      saved: r.saved === true,
      hideApplied: r.hideApplied === true,
      // Any status name; tracker.js resets it when it is not one of the
      // tracker's statuses (the list comes from the server).
      tStatus: typeof r.tStatus === "string" && r.tStatus.length <= 60
        && !/[\u0000-\u001f]/.test(r.tStatus) ? r.tStatus : "",
      tHideApplied: r.tHideApplied === true,
      tTrackedOnly: r.tTrackedOnly === true,
    };
  }

  /** URLSearchParams with the non-default shareable filters. */
  function filtersToParams(f) {
    const p = new URLSearchParams();
    if (f.tab !== DEFAULTS.tab) p.set("tab", f.tab);
    if (f.q.trim()) p.set("q", f.q.trim());
    for (const c of f.companies) p.append("company", c);
    if (f.category) p.set("category", f.category);
    for (const g of f.groups) p.append("group", g);
    if (f.state) p.set("state", f.state);
    if (f.newOnly) p.set("new", "1");
    if (f.newGrad) p.set("newgrad", "1");
    if (f.days) p.set("days", f.days);
    if (!f.ge) p.set("ge", "0");
    if (f.sort !== DEFAULTS.sort) p.set("sort", f.sort);
    return p;
  }

  function hasUrlFilters(params) {
    return URL_KEYS.some((k) => params.has(k));
  }

  function paramsToFilters(params) {
    return cleanFilters({
      tab: params.get("tab"), q: params.get("q") || "", companies: params.getAll("company"),
      category: params.get("category"), groups: params.getAll("group"),
      state: params.get("state"), newOnly: params.get("new") === "1",
      newGrad: params.get("newgrad") === "1", days: params.get("days"),
      ge: params.get("ge") !== "0", sort: params.get("sort"),
    });
  }

  /** Filters in use; the public marks filters count only on the public site,
   *  the tracker ones only in tracker mode. */
  function activeFilterCount(f, trackerMode) {
    let n = 0;
    if (f.q.trim()) n++;
    if (f.companies.length) n++;
    if (f.category) n++;
    if (f.groups.length) n++;
    if (f.state) n++;
    if (f.newOnly) n++;
    if (f.newGrad) n++;
    if (f.days) n++;
    if (!f.ge && f.tab === "intern") n++;
    if (trackerMode) {
      if (f.tStatus) n++;
      if (f.tHideApplied) n++;
      if (f.tTrackedOnly) n++;
    } else {
      if (f.saved) n++;
      if (f.hideApplied) n++;
    }
    return n;
  }

  // ------------------------------------------------------------ tracker mode + marks export

  /** {token, apiBase} from the config the local tracker server injects, or
   *  null (GitHub Pages, or anything that is not that exact shape). */
  function trackerConfig(w) {
    let t = null;
    try {
      t = w ? w.TRACKER : null;
    } catch (e) {
      return null;
    }
    if (!t || typeof t !== "object") return null;
    const token = t.token;
    const base = t.apiBase === undefined ? "/api" : t.apiBase;
    if (typeof token !== "string" || token.length < 16 || token.length > 512) return null;
    if (typeof base !== "string" || !/^\/[\w/-]*$/.test(base) || base.startsWith("//")) return null;
    return Object.freeze({token, apiBase: base.replace(/\/+$/, "") || "/api"});
  }

  function realDay(s) {
    const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s);
    if (!m) return false;
    const d = new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]));
    return d.getUTCFullYear() === +m[1] && d.getUTCMonth() === +m[2] - 1 && d.getUTCDate() === +m[3];
  }

  /** A stored mark -> false, true, or the "YYYY-MM-DD" it was set on. */
  function markValue(v) {
    if (!v) return false;
    return typeof v === "string" && realDay(v) ? v : true;
  }

  /** [[job_id, {saved, applied}]] for every exportable mark, sorted by id. */
  function markEntries(m) {
    const saved = (m && m.saved) || {};
    const applied = (m && m.applied) || {};
    const ids = Array.from(new Set(Object.keys(saved).concat(Object.keys(applied)))).sort();
    const out = [];
    for (const id of ids) {
      if (!id.trim() || id.length > 300) continue;
      const entry = {saved: markValue(saved[id]), applied: markValue(applied[id])};
      if (entry.saved || entry.applied) out.push([id, entry]);
    }
    return out;
  }

  /** The "Export my marks" file: {version, exported_at, marks: {job_id:
   *  {saved, applied}}}, the format apptracker/attention.py parse_marks reads.
   *  At most `limit` (MAX_MARKS) marks: the most recently dated ones. */
  function marksExport(m, now, limit) {
    let entries = markEntries(m);
    const cap = Math.max(0, Math.min(MAX_MARKS, limit === undefined ? MAX_MARKS : limit));
    if (entries.length > cap) {
      const when = (e) => {
        const days = [e[1].saved, e[1].applied].filter((v) => typeof v === "string");
        return days.length ? days.sort()[days.length - 1] : "";
      };
      entries = entries.map((e) => [e, when(e)])
        .sort((x, y) => (x[1] < y[1] ? 1 : x[1] > y[1] ? -1 : x[0][0] < y[0][0] ? -1 : 1))
        .slice(0, cap).map((x) => x[0])
        .sort((x, y) => (x[0] < y[0] ? -1 : 1));
    }
    const out = {};
    for (const [id, entry] of entries) out[id] = entry;
    const when = now instanceof Date && !Number.isNaN(now.getTime()) ? now : new Date();
    return {version: MARKS_VERSION, exported_at: when.toISOString().replace(/\.\d{3}Z$/, "Z"),
            marks: out};
  }

  // ------------------------------------------------------------ display helpers

  /** Only http(s) links are used; anything else (javascript:, data:) is dropped. */
  function safeUrl(url) {
    const s = str(url).trim();
    return /^https?:\/\/[^\s]+$/i.test(s) ? s : null;
  }

  /** {text, title, datetime?} for the Posted column. */
  function postedInfo(job, today) {
    if (job._day !== null) {
      const iso = isoOfDay(job._day);
      return {text: formatDay(job._day, today), datetime: iso,
              title: "Posted " + iso + " (" + ageText(today - job._day) + ")"};
    }
    if (job._plus) return {text: "30+ days", title: job.posted_label || "Posted 30+ days ago"};
    if (job.posted_label) {
      return {text: job.posted_label.replace(/^posted\s+/i, ""), title: job.posted_label};
    }
    if (job.is_new && job._seen !== null) {
      const iso = isoOfDay(job._seen);
      return {text: "seen " + formatDay(job._seen, today), datetime: iso,
              title: "Posted date not given; first seen " + iso};
    }
    return {text: "—", title: "Posted date not given"
            + (job._seen !== null ? "; first seen " + isoOfDay(job._seen) : "")};
  }

  /** "workday · External", "auto → greenhouse/cerebras", ... for status.json entries. */
  function sourceText(entry) {
    const platform = str(entry && entry.platform) || "?";
    const src = (entry && entry.source && typeof entry.source === "object") ? entry.source : {};
    if (src.resolved_platform) {
      return platform + " → " + str(src.resolved_platform)
        + (src.resolved_slug ? "/" + str(src.resolved_slug) : "");
    }
    if (src.slug) return platform + "/" + str(src.slug);
    if (src.site) return platform + " · " + (Array.isArray(src.site) ? src.site.join(", ") : str(src.site));
    return platform;
  }

  function relativeHours(hours) {
    if (hours < 1) return "less than an hour ago";
    if (hours < 36) {
      const h = Math.round(hours);
      return h + (h === 1 ? " hour ago" : " hours ago");
    }
    const d = Math.round(hours / 24);
    return d + (d === 1 ? " day ago" : " days ago");
  }

  // ------------------------------------------------------------ app state

  let ui = null;
  let jobs = [];
  let sortedCache = {};
  let filters = cleanFilters({});
  let marks = {saved: Object.create(null), applied: Object.create(null)};
  let view = [];
  let shown = 0;
  let today = 0;
  let searchTimer = 0;
  let dataReady = false;
  let tracker = null;             // trackerConfig() result; null on the public site
  let ext = null;                 // what tracker.js registered with attachTracker()
  let jobIndex = null;            // id -> job, built on first jobById()

  const $ = (id) => document.getElementById(id);

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function collectUi() {
    const u = {
      updated: $("updated"), totals: $("totals"), message: $("message"),
      tablist: document.querySelector('[role="tablist"]'), panel: $("results-panel"),
      tabs: {}, tabCounts: {},
      form: $("filters"), filtersMore: $("filters-more"), filtersActive: $("filters-active"),
      q: $("f-q"), sort: $("f-sort"),
      company: $("f-company"), companySummary: $("f-company-summary"),
      companyOptions: $("f-company-options"), companyClear: $("f-company-clear"),
      companyDone: $("f-company-done"),
      category: $("f-category"), state: $("f-state"), days: $("f-days"), groups: $("f-groups"),
      newOnly: $("f-new"), newGrad: $("f-newgrad"), ge: $("f-ge"), geWrap: $("f-ge-wrap"),
      saved: $("f-saved"), hideApplied: $("f-hide-applied"),
      savedCount: $("f-saved-count"), appliedCount: $("f-applied-count"),
      reset: $("f-reset"), copy: $("f-copy"), copyStatus: $("f-copy-status"),
      resultsHeading: $("results-heading"), count: $("result-count"), table: $("jobs-table"),
      body: $("jobs-body"), empty: $("empty"), emptyReset: $("empty-reset"), more: $("more"),
      statusSummary: $("status-summary"), manual: $("manual"), manualLinks: $("manual-links"),
      statusBody: $("status-body"),
      marksFieldset: $("f-marks"), marksNote: $("marks-note"), exportMarks: $("export-marks"),
      exportStatus: $("export-marks-status"),
    };
    for (const t of TAB_IDS) {
      u.tabs[t] = $("tab-" + t);
      u.tabCounts[t] = $("count-" + t);
    }
    return u.body && u.tablist ? u : null;
  }

  // ------------------------------------------------------------ storage

  function loadMarks() {
    const out = {saved: Object.create(null), applied: Object.create(null)};
    try {
      const raw = JSON.parse(localStorage.getItem(MARKS_KEY) || "null");
      for (const kind of ["saved", "applied"]) {
        const src = raw && typeof raw[kind] === "object" && raw[kind] ? raw[kind] : {};
        for (const k of Object.keys(src)) if (src[k]) out[kind][k] = str(src[k]);
      }
    } catch (e) { /* private mode or bad JSON: start empty */ }
    return out;
  }

  function saveMarks() {
    try {
      localStorage.setItem(MARKS_KEY, JSON.stringify(marks));
    } catch (e) { /* storage full or blocked: marks last for this page only */ }
  }

  function loadStoredFilters() {
    try {
      return JSON.parse(localStorage.getItem(FILTERS_KEY) || "null");
    } catch (e) {
      return null;
    }
  }

  /** URL filters win (shared links); otherwise the ones remembered in localStorage. */
  function initialFilters() {
    const stored = loadStoredFilters();
    const params = new URLSearchParams(window.location.search);
    if (hasUrlFilters(params)) {
      const f = paramsToFilters(params);
      if (stored && typeof stored === "object") {
        const personal = {};
        for (const k of PERSONAL_KEYS) personal[k] = stored[k];
        return cleanFilters(Object.assign({}, f, personal));
      }
      return f;
    }
    return cleanFilters(stored);
  }

  function persist() {
    const qs = filtersToParams(filters).toString();
    try {
      const url = window.location.pathname + (qs ? "?" + qs : "") + window.location.hash;
      window.history.replaceState(null, "", url);
    } catch (e) { /* file:// or sandboxed frame */ }
    try {
      localStorage.setItem(FILTERS_KEY, JSON.stringify(filters));
    } catch (e) { /* storage blocked */ }
  }

  // ------------------------------------------------------------ controls

  function checkedValues(container) {
    return Array.from(container.querySelectorAll('input[type="checkbox"]:checked'),
                      (i) => i.value);
  }

  /** Puts `filters` into the controls. The search box is only written when
   *  withSearch is set, so a pending debounced search is never overwritten. */
  function syncControls(withSearch) {
    if (withSearch) ui.q.value = filters.q;
    ui.sort.value = filters.sort;
    ui.category.value = filters.category;
    ui.state.value = filters.state;
    ui.days.value = filters.days;
    for (const box of ui.groups.querySelectorAll('input[type="checkbox"]')) {
      box.checked = filters.groups.includes(box.value);
    }
    const chosen = new Set(filters.companies);
    for (const box of ui.companyOptions.querySelectorAll('input[type="checkbox"]')) {
      box.checked = chosen.has(box.value);
    }
    ui.companySummary.textContent = filters.companies.length === 0 ? "All companies"
      : filters.companies.length === 1 ? filters.companies[0]
        : filters.companies.length + " companies";
    ui.newOnly.checked = filters.newOnly;
    ui.newGrad.checked = filters.newGrad;
    ui.ge.checked = filters.ge;
    ui.geWrap.hidden = filters.tab !== "intern";
    ui.saved.checked = filters.saved;
    ui.hideApplied.checked = filters.hideApplied;
    for (const t of TAB_IDS) {
      const on = t === filters.tab;
      ui.tabs[t].setAttribute("aria-selected", String(on));
      ui.tabs[t].tabIndex = on ? 0 : -1;
    }
    ui.panel.setAttribute("aria-labelledby", "tab-" + filters.tab);
    for (const th of ui.table.querySelectorAll("th[data-sort]")) {
      const key = th.getAttribute("data-sort");
      th.setAttribute("aria-sort", key !== filters.sort ? "none"
        : key === "posted" ? "descending" : "ascending");
    }
    const n = activeFilterCount(filters, Boolean(tracker));
    ui.filtersActive.textContent = n ? "(" + n + " active)" : "";
    if (ext && typeof ext.syncFilters === "function") ext.syncFilters(filters);
  }

  function renderMarkCounts() {
    const s = Object.keys(marks.saved).length;
    const a = Object.keys(marks.applied).length;
    ui.savedCount.textContent = s ? "(" + fmt(s) + ")" : "";
    ui.appliedCount.textContent = a ? "(" + fmt(a) + ")" : "";
  }

  /** Changes some filters (plus the current search text) and re-renders. */
  function update(patch) {
    clearTimeout(searchTimer);
    filters = cleanFilters(Object.assign({}, filters, {q: ui.q.value}, patch || {}));
    syncControls(false);
    persist();
    refresh();
  }

  function resetFilters() {
    filters = cleanFilters({tab: filters.tab, sort: filters.sort});
    syncControls(true);
    persist();
    refresh();
  }

  function setTab(tab, focus) {
    if (!TAB_IDS.includes(tab)) return;
    update({tab});
    if (focus) ui.tabs[tab].focus();
  }

  function copyLink() {
    const done = (ok) => {
      ui.copyStatus.textContent = ok ? "Link copied." : "Copy the address from the address bar.";
      setTimeout(() => { ui.copyStatus.textContent = ""; }, 4000);
    };
    const url = window.location.href;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(url).then(() => done(true), () => done(false));
    } else {
      done(false);
    }
  }

  function bind() {
    ui.form.addEventListener("submit", (e) => { e.preventDefault(); update(); });
    ui.q.addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => update(), DEBOUNCE_MS);
    });
    ui.sort.addEventListener("change", () => update({sort: ui.sort.value}));
    ui.category.addEventListener("change", () => update({category: ui.category.value}));
    ui.state.addEventListener("change", () => update({state: ui.state.value}));
    ui.days.addEventListener("change", () => update({days: ui.days.value}));
    ui.groups.addEventListener("change", () => update({groups: checkedValues(ui.groups)}));
    ui.companyOptions.addEventListener("change",
      () => update({companies: checkedValues(ui.companyOptions)}));
    ui.companyClear.addEventListener("click", () => update({companies: []}));
    const companySummaryEl = ui.company.querySelector("summary");
    ui.companyDone.addEventListener("click", () => {
      ui.company.open = false;
      companySummaryEl.focus();
    });
    ui.company.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && ui.company.open) {
        e.preventDefault();
        ui.company.open = false;
        companySummaryEl.focus();
      }
    });
    document.addEventListener("click", (e) => {
      if (ui.company.open && !ui.company.contains(e.target)) ui.company.open = false;
    });
    // Close the menu when keyboard focus leaves it (Tab past "Done").
    ui.company.addEventListener("focusout", (e) => {
      if (ui.company.open && e.relatedTarget && !ui.company.contains(e.relatedTarget)) {
        ui.company.open = false;
      }
    });
    ui.newOnly.addEventListener("change", () => update({newOnly: ui.newOnly.checked}));
    ui.newGrad.addEventListener("change", () => update({newGrad: ui.newGrad.checked}));
    ui.ge.addEventListener("change", () => update({ge: ui.ge.checked}));
    ui.saved.addEventListener("change", () => update({saved: ui.saved.checked}));
    ui.hideApplied.addEventListener("change",
      () => update({hideApplied: ui.hideApplied.checked}));
    ui.reset.addEventListener("click", resetFilters);
    ui.emptyReset.addEventListener("click", resetFilters);
    ui.copy.addEventListener("click", copyLink);
    ui.more.addEventListener("click", () => {
      const first = shown;
      renderMore();
      // When the button disappears, move focus to the first new row instead of losing it.
      if (ui.more.hidden && ui.body.rows[first]) {
        const target = ui.body.rows[first].querySelector(".job-title, button");
        if (target) {
          if (!target.matches("a, button")) target.tabIndex = -1;
          target.focus();
        }
      }
    });

    for (const t of TAB_IDS) ui.tabs[t].addEventListener("click", () => setTab(t, false));
    ui.tablist.addEventListener("keydown", (e) => {
      const i = TAB_IDS.indexOf(filters.tab);
      let next = null;
      if (e.key === "ArrowRight") next = TAB_IDS[(i + 1) % TAB_IDS.length];
      else if (e.key === "ArrowLeft") next = TAB_IDS[(i + TAB_IDS.length - 1) % TAB_IDS.length];
      else if (e.key === "Home") next = TAB_IDS[0];
      else if (e.key === "End") next = TAB_IDS[TAB_IDS.length - 1];
      if (next) {
        e.preventDefault();
        setTab(next, true);
      }
    });
    for (const btn of ui.table.querySelectorAll("button.sort-btn")) {
      btn.addEventListener("click", () => update({sort: btn.getAttribute("data-sort")}));
    }
    ui.body.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-mark]");
      if (btn && !tracker) toggleMark(btn);
    });
    window.addEventListener("storage", (e) => {
      if (e.key === MARKS_KEY && !tracker) {
        marks = loadMarks();
        renderMarkCounts();
        for (const tr of ui.body.rows) paintMarks(tr);
      }
    });
    if (ui.exportMarks) ui.exportMarks.addEventListener("click", exportMarks);
  }

  /** Downloads the marks as a JSON file built in the page (a Blob URL):
   *  no network request, nothing leaves the browser. */
  function exportMarks() {
    const all = loadMarks();
    const total = markEntries(all).length;
    const data = marksExport(all, new Date());
    const n = Object.keys(data.marks).length;
    const say = (text) => {
      if (!ui.exportStatus) return;
      ui.exportStatus.textContent = text;
      setTimeout(() => { if (ui.exportStatus.textContent === text) ui.exportStatus.textContent = ""; },
                 8000);
    };
    if (!n) {
      say("No saved or applied marks in this browser yet.");
      return;
    }
    try {
      const blob = new Blob([JSON.stringify(data, null, 1) + "\n"], {type: "application/json"});
      const url = URL.createObjectURL(blob);
      const a = el("a");
      a.href = url;
      a.download = "semi-jobs-marks-" + isoOfDay(localDayNumber(new Date())) + ".json";
      a.hidden = true;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
      say(n < total
        ? "Saved the " + fmt(n) + " most recent of " + fmt(total) + " marks to a file (the tracker"
          + " imports at most " + fmt(MAX_MARKS) + " at a time). Import it in the tracker's Settings."
        : "Saved " + fmt(n) + (n === 1 ? " mark" : " marks")
          + " to a file. Import it in the tracker's Settings.");
    } catch (e) {
      say("Could not create the file in this browser.");
    }
  }

  // ------------------------------------------------------------ marks

  function paintMarks(tr) {
    const id = tr.getAttribute("data-id");
    for (const btn of tr.querySelectorAll("button[data-mark]")) {
      const kind = btn.getAttribute("data-mark");
      const on = Boolean(marks[kind][id]);
      btn.setAttribute("aria-pressed", String(on));
      if (kind === "saved") btn.firstChild.textContent = on ? "★" : "☆";
      tr.classList.toggle("is-" + kind, on);
    }
  }

  function toggleMark(btn) {
    const tr = btn.closest("tr");
    const id = tr && tr.getAttribute("data-id");
    const kind = btn.getAttribute("data-mark");
    if (!id || !has(marks, kind)) return;
    if (marks[kind][id]) delete marks[kind][id];
    else marks[kind][id] = new Date().toISOString().slice(0, 10);
    saveMarks();
    paintMarks(tr);
    renderMarkCounts();
  }

  // ------------------------------------------------------------ results

  function tagChip(tag) {
    const info = TAG_INFO[tag] || {text: tag, title: tag, cls: "tag-other"};
    const chip = el("span", "tag " + info.cls, info.text);
    chip.title = info.title;
    return chip;
  }

  function markButton(kind, job) {
    const on = Boolean(marks[kind][job.id]);
    const what = job.title + " at " + job.company;
    const btn = el("button", "mark mark-" + kind);
    btn.type = "button";
    btn.setAttribute("data-mark", kind);
    btn.setAttribute("aria-pressed", String(on));
    if (kind === "saved") {
      btn.appendChild(el("span", "mark-icon", on ? "★" : "☆")).setAttribute("aria-hidden", "true");
      btn.setAttribute("aria-label", "Save: " + what);
      btn.title = "Save";
    } else {
      btn.appendChild(el("span", "mark-icon", "✓")).setAttribute("aria-hidden", "true");
      btn.setAttribute("aria-label", "Applied: " + what);
      btn.title = "Mark as applied";
    }
    return btn;
  }

  function renderRow(job) {
    const tr = el("tr", "job");
    tr.setAttribute("data-id", job.id);
    if (!tracker && marks.saved[job.id]) tr.classList.add("is-saved");
    if (!tracker && marks.applied[job.id]) tr.classList.add("is-applied");

    const title = el("td", "c-title");
    const url = safeUrl(job.url);
    const link = el(url ? "a" : "span", "job-title", job.title || "(untitled)");
    if (url) {
      link.href = url;
      link.target = "_blank";
      link.rel = "noopener";
      link.appendChild(el("span", "sr-only", " (opens in a new tab)"));
    }
    title.appendChild(link);
    if (job.is_new) {
      title.appendChild(document.createTextNode(" "));
      title.appendChild(el("span", "badge badge-new", "New"));
    }
    tr.appendChild(title);

    const company = el("td", "c-company");
    company.appendChild(el("span", "company-name", job.company));
    if (job.category) {
      company.appendChild(el("span", "sub", CATEGORIES[job.category] || job.category));
    }
    tr.appendChild(company);

    const loc = el("td", "c-loc");
    loc.appendChild(el("span", "loc-text", job.location || "Location not given"));
    if (job.location_uncertain) {
      loc.classList.add("uncertain");
      const mark = el("span", "uncertain-mark", "?");
      mark.setAttribute("aria-hidden", "true");
      loc.title = "Location not confirmed to be in the US";
      loc.appendChild(mark);
      loc.appendChild(el("span", "sr-only", " (US location not confirmed)"));
    }
    tr.appendChild(loc);

    tr.appendChild(el("td", "c-type", job.type));

    const tags = el("td", "c-tags");
    for (const t of job.tags) tags.appendChild(tagChip(t));
    tr.appendChild(tags);

    const posted = el("td", "c-posted");
    const info = postedInfo(job, today);
    const time = el(info.datetime ? "time" : "span", "", info.text);
    if (info.datetime) time.setAttribute("datetime", info.datetime);
    time.title = info.title;
    posted.appendChild(time);
    tr.appendChild(posted);

    const marksCell = el("td", "c-marks");
    if (!tracker) {
      marksCell.appendChild(markButton("saved", job));
      marksCell.appendChild(markButton("applied", job));
    } else if (ext) {
      // Tracker mode: the tracker's status control instead of the public marks.
      try {
        marksCell.appendChild(ext.cell(job));
        const cls = ext.rowClass ? ext.rowClass(job) : "";
        if (cls) tr.classList.add(cls);
      } catch (e) {
        marksCell.appendChild(el("span", "muted", "?"));
      }
    }
    tr.appendChild(marksCell);
    return tr;
  }

  function updateCount() {
    if (!view.length) {
      ui.count.textContent = "No " + TAB_NOUN[filters.tab][1] + " match these filters.";
      return;
    }
    const noun = TAB_NOUN[filters.tab][view.length === 1 ? 0 : 1];
    let text = fmt(view.length) + " " + noun;
    if (shown < view.length) text += " · showing the first " + fmt(shown);
    ui.count.textContent = text;
  }

  function renderMore() {
    const end = Math.min(view.length, shown + PAGE_SIZE);
    const frag = document.createDocumentFragment();
    for (let i = shown; i < end; i++) frag.appendChild(renderRow(view[i]));
    ui.body.appendChild(frag);
    shown = end;
    const left = view.length - shown;
    ui.more.hidden = left <= 0;
    ui.more.textContent = "Show " + fmt(Math.min(PAGE_SIZE, left)) + " more (of "
      + fmt(left) + " left)";
    updateCount();
  }

  /** keepPage: show at least as many rows as before and keep the scroll
   *  position (the tracker re-renders after a status change). */
  function refresh(keepPage) {
    if (!dataReady) return;
    const before = keepPage ? shown : 0;
    const scrollY = keepPage && typeof window.scrollY === "number" ? window.scrollY : null;
    if (!sortedCache[filters.sort]) sortedCache[filters.sort] = sortJobs(jobs, filters.sort);
    const res = filterJobs(sortedCache[filters.sort], filters,
                           {today, marks, trackerMode: Boolean(tracker), track: ext});
    view = res.list;
    for (const t of TAB_IDS) ui.tabCounts[t].textContent = "(" + fmt(res.counts[t]) + ")";
    shown = 0;
    ui.body.textContent = "";
    ui.table.hidden = view.length === 0;
    ui.empty.hidden = view.length !== 0;
    renderMore();
    while (shown < Math.min(before, view.length)) renderMore();
    if (scrollY !== null && typeof window.scrollTo === "function") window.scrollTo(0, scrollY);
  }

  // ------------------------------------------------------------ header + options

  function renderHeader(data) {
    ui.updated.textContent = "";
    const gen = data.generated_at ? new Date(data.generated_at) : null;
    if (gen && !Number.isNaN(gen.getTime())) {
      const hours = (Date.now() - gen.getTime()) / 3600000;
      const time = el("time", "", gen.toLocaleString(undefined,
                                                      {dateStyle: "medium", timeStyle: "short"}));
      time.setAttribute("datetime", gen.toISOString());
      ui.updated.append("Updated ", time, " (" + relativeHours(Math.max(0, hours)) + ")");
      if (hours > STALE_HOURS) {
        ui.updated.classList.add("stale");
        ui.updated.append(" · the daily update may have failed, so the list may be out of date");
      }
    } else {
      ui.updated.textContent = "Update time unknown";
    }

    const c = data.counts && typeof data.counts === "object" ? data.counts : computeCounts(jobs);
    const byType = c.by_type || {};
    const byGroup = c.by_group || {};
    ui.totals.textContent = "";
    const item = (n, label, cls) => {
      const li = el("li", cls || "");
      li.appendChild(el("strong", "", fmt(n)));
      li.append(" " + label);
      ui.totals.appendChild(li);
    };
    item(c.total, Number(c.total) === 1 ? "opening" : "openings");
    item(byType[FULL_TIME], "full-time");
    item(byType[INTERN], "intern");
    if (Number(byType.Other)) item(byType.Other, "other");
    item(c.new, "new this week", "total-new");
    item(c.new_grad, "new grad");
    item(byGroup.A, "in group A");
    item(byGroup.B, "in group B");
    item(byGroup[GE], "general engineering");
  }

  function countBy(key) {
    const m = new Map();
    for (const j of jobs) m.set(j[key], (m.get(j[key]) || 0) + 1);
    return m;
  }

  function option(value, text) {
    const o = el("option", "", text);
    o.value = value;
    return o;
  }

  function buildOptions() {
    // Companies (checkboxes), keeping remembered ones that have no jobs today.
    const companies = countBy("company");
    for (const c of filters.companies) if (!companies.has(c)) companies.set(c, 0);
    const names = Array.from(companies.keys()).filter(Boolean).sort(collator.compare);
    ui.companyOptions.textContent = "";
    for (const name of names) {
      const label = el("label", "check");
      const box = el("input");
      box.type = "checkbox";
      box.name = "company";
      box.value = name;
      label.append(box, " " + name + " ");
      label.appendChild(el("span", "muted", "(" + fmt(companies.get(name)) + ")"));
      ui.companyOptions.appendChild(label);
    }

    // Company types: known ones first, then anything new in the data.
    const cats = countBy("category");
    while (ui.category.options.length > 1) ui.category.remove(1);
    if (filters.category && !cats.has(filters.category)) cats.set(filters.category, 0);
    const catKeys = Object.keys(CATEGORIES).concat(
      Array.from(cats.keys()).filter((k) => k && !has(CATEGORIES, k)));
    for (const k of catKeys) {
      ui.category.appendChild(option(k, (CATEGORIES[k] || k) + " (" + fmt(cats.get(k) || 0) + ")"));
    }

    // States present in the data, plus "unknown" and a remembered one.
    const states = countBy("state");
    if (filters.state && filters.state !== NO_STATE && !states.has(filters.state)) {
      states.set(filters.state, 0);
    }
    while (ui.state.options.length > 1) ui.state.remove(1);
    const codes = Array.from(states.keys()).filter(Boolean).sort();
    for (const code of codes) {
      const name = STATE_NAMES[code];
      ui.state.appendChild(option(code, code + (name ? " – " + name : "") + " ("
        + fmt(states.get(code)) + ")"));
    }
    if (states.get("") || filters.state === NO_STATE) {
      ui.state.appendChild(option(NO_STATE, "Unknown / remote (" + fmt(states.get("") || 0) + ")"));
    }
    syncControls(false);
  }

  // ------------------------------------------------------------ status footer

  function cell(text, cls) {
    return el("td", cls || "", text);
  }

  function num(v) {
    return v === null || v === undefined || v === "" ? "–" : fmt(v);
  }

  function dateTimeText(iso) {
    if (!iso) return null;
    const d = new Date(iso);
    return Number.isNaN(d.getTime()) ? str(iso)
      : d.toLocaleString(undefined, {dateStyle: "medium", timeStyle: "short"});
  }

  function companyLink(entry) {
    const url = safeUrl(entry.careers_url);
    const node = el(url ? "a" : "span", "", str(entry.name) || "(unnamed)");
    if (url) {
      node.href = url;
      node.target = "_blank";
      node.rel = "noopener";
    }
    return node;
  }

  function statusRank(e) {
    return e.ok === false ? 0 : e.ok === null || e.ok === undefined ? 1 : 2;
  }

  function renderStatus(data) {
    const list = (data && Array.isArray(data.companies) ? data.companies : [])
      .filter((e) => e && typeof e === "object");
    const manual = list.filter((e) => e.manual === true);
    const scraped = list.filter((e) => e.manual !== true);
    const ok = scraped.filter((e) => e.ok === true).length;
    const failed = scraped.filter((e) => e.ok === false).length;
    const notRun = scraped.length - ok - failed;

    ui.statusSummary.textContent = "";
    ui.statusSummary.append(fmt(ok) + " of " + fmt(scraped.length) + " scraped sources OK");
    if (failed) {
      ui.statusSummary.append(", ");
      ui.statusSummary.appendChild(el("strong", "status-failed", fmt(failed) + " failed"));
      ui.statusSummary.append(" (their earlier postings stay listed)");
    }
    if (notRun) ui.statusSummary.append(", " + fmt(notRun) + " not run yet");
    if (manual.length) {
      ui.statusSummary.append("; " + fmt(manual.length) + " "
        + (manual.length === 1 ? "company is" : "companies are") + " linked below");
    }
    const when = dateTimeText(data && data.generated_at);
    ui.statusSummary.append(when ? ". Checked " + when + "." : ".");

    ui.manualLinks.textContent = "";
    ui.manual.hidden = manual.length === 0;
    for (const e of manual.slice().sort((a, b) => collator.compare(str(a.name), str(b.name)))) {
      const li = el("li");
      li.appendChild(companyLink(e));
      if (e.category) li.appendChild(el("span", "sub", CATEGORIES[e.category] || str(e.category)));
      ui.manualLinks.appendChild(li);
    }

    ui.statusBody.textContent = "";
    const rows = scraped.slice().sort((a, b) => (statusRank(a) - statusRank(b))
      || collator.compare(str(a.name), str(b.name)));
    for (const e of rows) {
      const tr = el("tr", e.ok === false ? "is-failed" : "");
      const st = el("td", "c-status");
      if (e.ok === true) {
        st.appendChild(el("span", "ok", "✓")).setAttribute("aria-hidden", "true");
        st.appendChild(el("span", "sr-only", "OK"));
      } else if (e.ok === false) {
        const det = el("details", "error");
        const sum = el("summary");
        sum.appendChild(el("span", "fail", "✗")).setAttribute("aria-hidden", "true");
        sum.append(" Failed");
        det.append(sum, el("p", "error-text", str(e.error) || "Unknown error"));
        st.appendChild(det);
        tr.title = str(e.error);
      } else {
        st.appendChild(el("span", "muted", "–")).setAttribute("aria-hidden", "true");
        st.appendChild(el("span", "sr-only", "Not run yet"));
        tr.title = "Not run yet";
      }
      tr.appendChild(st);

      const name = el("td", "c-name");
      name.appendChild(companyLink(e));
      if (e.category) name.appendChild(el("span", "sub", CATEGORIES[e.category] || str(e.category)));
      tr.appendChild(name);

      const src = cell(sourceText(e), "c-source");
      if (e.duration_s !== null && e.duration_s !== undefined) {
        src.title = "Last run took " + e.duration_s + " s";
      }
      tr.appendChild(src);
      tr.appendChild(cell(num(e.full_time), "num"));
      tr.appendChild(cell(num(e.interns), "num"));
      tr.appendChild(cell(num(e.other), "num"));
      tr.appendChild(cell(num(e.new), "num"));
      tr.appendChild(cell(num(e.us) + " / " + num(e.total), "num"));
      const last = cell(dateTimeText(e.last_success) || "never", "c-last");
      if (e.last_run) last.title = "Last run " + dateTimeText(e.last_run);
      tr.appendChild(last);
      ui.statusBody.appendChild(tr);
    }
  }

  // ------------------------------------------------------------ loading

  function loadJson(url) {
    return fetch(url, {cache: "no-cache"}).then((r) => {
      if (!r.ok) throw new Error("HTTP " + r.status + (r.statusText ? " " + r.statusText : ""));
      return r.json();
    });
  }

  function showMessage(text) {
    ui.message.textContent = text;
    if (window.location.protocol === "file:") {
      ui.message.append(" Browsers block data files on pages opened from disk; serve the folder"
        + " instead, e.g. python -m http.server 8000 -d site, then open http://localhost:8000.");
    }
    ui.message.hidden = false;
  }

  function onJobs(data) {
    if (!data || typeof data !== "object" || !Array.isArray(data.jobs)) {
      onJobsError(new Error("the file has no jobs list"));
      return;
    }
    jobs = prepareJobs(data.jobs, dayNumber(data.generated_at));
    sortedCache = {};
    jobIndex = null;
    renderHeader(data);
    buildOptions();
    dataReady = true;
    refresh();
    // The rows push the footer down; keep a #sources link pointing at it.
    let target = null;
    try {
      const hash = window.location.hash.slice(1);
      target = hash ? document.getElementById(decodeURIComponent(hash)) : null;
    } catch (e) { /* malformed hash */ }
    if (target) target.scrollIntoView();
  }

  function onJobsError(err) {
    showMessage("Could not load the job list (" + JOBS_URL + "): "
      + (err && err.message ? err.message : String(err)) + ".");
    ui.updated.textContent = "No data loaded";
    ui.count.textContent = "No jobs to show.";
    ui.table.hidden = true;
    for (const t of TAB_IDS) ui.tabCounts[t].textContent = "";
  }

  function onStatusError(err) {
    ui.statusSummary.textContent = "Could not load the source status (" + STATUS_URL + "): "
      + (err && err.message ? err.message : String(err)) + ".";
    ui.statusSummary.classList.add("status-failed");
    const details = document.getElementById("status-details");
    if (details) details.hidden = true;
  }

  // ------------------------------------------------------------ tracker mode

  /** Hides the per-browser marks and loads tracker.js (same origin, allowed
   *  by the local server's CSP). Only called when window.TRACKER is valid. */
  function enterTrackerMode() {
    document.body.classList.add("tracker-mode");
    if (ui.marksFieldset) ui.marksFieldset.hidden = true;
    if (ui.marksNote) ui.marksNote.hidden = true;
    const head = ui.table.querySelector("th.c-marks");
    if (head) head.textContent = "Status";
    const script = el("script");
    script.src = TRACKER_SCRIPT;
    script.addEventListener("error", () => {
      showMessage("Could not load the tracker (" + TRACKER_SCRIPT + "). Reload the page;"
        + " if that does not help, restart the tracker.");
    });
    document.head.appendChild(script);
  }

  /** Called by tracker.js once it has loaded. ext: {cell(job) -> Node,
   *  rowClass(job) -> string, status(id), applied(id), syncFilters(f)}. */
  function attachTracker(extension) {
    if (!tracker || !extension || typeof extension.cell !== "function") return false;
    ext = extension;
    if (ui) {
      syncControls(false);
      refresh();
    }
    return true;
  }

  /** A published-site address cleaned exactly like apptracker/settings.py
   *  clean_pages_url: "https://host[:port]/path/", or "" when it is empty or
   *  not accepted (not https, a user name or password, a backslash, space or
   *  control character, a query or fragment, a host that is not a DNS name, a
   *  bad port, a path with other than A-Z a-z 0-9 . _ ~ % / -). */
  function pagesBase(s) {
    const raw = str(s).trim();
    if (!raw || raw.length > 2000 || /[\\\s\u0000-\u001f\u007f?#]/.test(raw)) return "";
    if (!/^https:\/\//i.test(raw)) return "";
    const rest = raw.slice(8);
    const slash = rest.indexOf("/");
    const netloc = slash < 0 ? rest : rest.slice(0, slash);
    const path = slash < 0 ? "/" : rest.slice(slash);
    if (netloc.includes("@")) return "";
    const m = /^([^:]*)(?::(\d*))?$/.exec(netloc);
    if (!m) return "";
    const host = m[1].toLowerCase().replace(/\.+$/, "");
    const port = m[2] ? Number(m[2]) : null;
    if (!/^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$/.test(host)) {
      return "";
    }
    const last = host.slice(host.lastIndexOf(".") + 1);
    if (/^\d+$/.test(last) || /^0x[0-9a-f]*$/.test(last)) return "";   // an IPv4 address, not a name
    if (port !== null && !(port >= 1 && port <= 65535)) return "";
    if (!/^\/[A-Za-z0-9._~%/-]*$/.test(path)) return "";
    return "https://" + (port === null || port === 443 ? host : host + ":" + port)
      + (path.endsWith("/") ? path : path + "/");
  }

  /** <pages address>data/<file>, or null when pagesBase does not accept it. */
  function pagesDataUrl(base, file) {
    const b = pagesBase(base);
    return b ? b + "data/" + file : null;
  }


  /** Tracker mode only: shows the job list of the published site instead of
   *  the local copy (until the page is reloaded). No token or cookie goes there. */
  function loadJobsFrom(base) {
    const url = pagesDataUrl(base, "jobs.json");
    if (!tracker) return Promise.reject(new Error("only in tracker mode"));
    if (!url) return Promise.reject(new Error("the address must start with https://"));
    return loadJson(url).then((data) => {
      if (!data || typeof data !== "object" || !Array.isArray(data.jobs)) {
        throw new Error("the file has no jobs list");
      }
      onJobs(data);
      return {count: jobs.length, generated_at: str(data.generated_at) || null, url};
    });
  }

  function jobById(id) {
    if (!jobIndex) {
      jobIndex = new Map();
      for (const j of jobs) jobIndex.set(j.id, j);
    }
    return jobIndex.get(id) || null;
  }

  function init() {
    ui = collectUi();
    if (!ui) return;
    tracker = trackerConfig(typeof window === "undefined" ? null : window);
    today = localDayNumber(new Date());
    marks = loadMarks();
    filters = initialFilters();
    const narrow = window.matchMedia && window.matchMedia("(max-width: 640px)").matches;
    if (narrow && activeFilterCount(filters, Boolean(tracker)) === 0) ui.filtersMore.open = false;
    if (tracker) enterTrackerMode();
    bind();
    syncControls(true);
    renderMarkCounts();
    persist();
    loadJson(JOBS_URL).then(onJobs, onJobsError).catch((err) => {
      showMessage("Something went wrong while showing the jobs: "
        + (err && err.message ? err.message : String(err)) + ".");
    });
    loadJson(STATUS_URL).then(renderStatus, onStatusError).catch((err) => {
      onStatusError(err);
    });
  }

  return {
    init, dayNumber, localDayNumber, parseLabel, prepareJobs, sortJobs, inTab, filterJobs,
    computeCounts, cleanFilters, filtersToParams, paramsToFilters, hasUrlFilters,
    activeFilterCount, safeUrl, postedInfo, sourceText, DEFAULTS, PAGE_SIZE,
    trackerConfig, marksExport, markValue, markEntries, pagesDataUrl, UNTRACKED, MAX_MARKS,
    // used by tracker.js (tracker mode only)
    attachTracker, jobById,
    isTrackerMode: () => Boolean(tracker),
    getFilters: () => Object.assign({}, filters),
    updateFilters: (patch) => { if (ui) update(patch); },
    rerender: (opts) => refresh(Boolean(opts && opts.keepPage)),
    loadJobsFrom,
    showMessage: (text) => { if (ui) showMessage(text); },
  };
})();

if (typeof module === "object" && module.exports) {
  module.exports = SemiJobs;
} else if (typeof document !== "undefined") {
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", SemiJobs.init);
  else SemiJobs.init();
}
