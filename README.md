# semi-jobs

A daily list of current **US semiconductor job openings**, full-time and
intern, in two role groups:

- **A. Process / Device / MEMS** (etch, litho, CVD/ALD, CMP, metrology, yield,
  device, TCAD, reliability, GaN/SiC, MEMS, ...)
- **B. Thermal / CFD / Packaging** (thermal, cooling, CFD, advanced packaging,
  interposer, hybrid bonding, flip chip, chiplet, ...)

Intern and new-grad postings that are engineering but fit neither group are
kept and tagged **General engineering**.

A Python scraper reads the public job feeds behind each company's own careers
site, keeps the US postings whose title matches the keywords, and writes JSON
files. A static page (plain HTML/CSS/JS, no build step) shows them with
filters. GitHub Actions runs the scraper once a day and publishes the site with
GitHub Pages at `https://<user>.github.io/semi-jobs/`.

## Sources and ground rules

- **Only the companies' own career sites** and the job platforms they run on:
  Workday, Greenhouse, Lever, Ashby (SmartRecruiters is written but disabled,
  see Design decisions). Never LinkedIn, Indeed, Glassdoor, Handshake,
  ZipRecruiter or any other aggregator.
- **No circumvention.** No bot-protection bypass, CAPTCHAs, logins or session
  tokens. A company whose site blocks plain requests, or that has no public
  feed, is `platform: manual`: the site shows it as a link.
- **Polite.** Every request goes through `scraper/http.py`: User-Agent
  `semi-jobs-tracker/1.0 (+<repo URL>)`, at most one request per 0.5 s per
  host, at most 4 hosts in parallel, 30 s timeout, 429/5xx retried up to 3
  times with exponential backoff (2, 4, 8 s). Lever is spaced 1 s apart (its
  robots.txt `Crawl-delay`). One run a day.
- **Resilient.** One failing company never stops the run. It is marked failed
  in the status panel, and its postings stay listed and are not closed.
- **No secrets, keys or paid services.**

Tracked companies (see `config/companies.yaml`): Micron, Samsung Austin
Semiconductor, Analog Devices, Microchip, NXP, Wolfspeed, Lumentum, KLA,
Entegris, Silfex, Intel, NVIDIA, GlobalFoundries, Broadcom, Marvell, Applied
Materials, Cadence (Workday); Cerebras, Lightmatter, PsiQuantum, Substrate,
Fab2 (formerly Atomic Semi), Etched, Tenstorrent, d-Matrix, SambaNova
(Greenhouse / Ashby). Manual links for now: Amkor, TSMC, Texas Instruments,
AMD, Lam Research, Qualcomm, ASML, Synopsys, Ayar Labs.

## Running locally

Python 3.11 or newer. From the `semi-jobs` folder:

| Step | macOS / Linux | Windows (PowerShell or cmd) |
|---|---|---|
| Create the venv | `python3 -m venv .venv` | `py -m venv .venv` |
| Activate it | `source .venv/bin/activate` | PowerShell: `.venv\Scripts\Activate.ps1`  cmd: `.venv\Scripts\activate.bat` |
| Install | `pip install -r requirements.txt` | same |
| Check every source (first page only) | `python -m scraper --validate` | same |
| One company | `python -m scraper --only Micron` | same |
| Full run (writes `site/data/`, `state/`) | `python -m scraper` | same |
| Full run without per-job detail requests | `python -m scraper --no-details` | same |
| Preview the site | `python -m http.server 8000 -d site`, then open http://localhost:8000 | same |
| Tests (offline) | `python -m pytest -q` | same |

Without activating, call the venv's Python directly, e.g.
`.venv\Scripts\python -m scraper --validate` on Windows or
`.venv/bin/python -m scraper --validate` elsewhere. If PowerShell refuses to
run `Activate.ps1`, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`
once, or just use `.venv\Scripts\python`.

Notes:

- `--only NAME` is case-insensitive: an exact name, else a unique part of one
  (`--only "samsung"`). Quote names with spaces. It updates only that company;
  the others keep their postings and status. `--validate --only NAME` checks
  just one source.
- `--validate` prints `Company / Platform / Status / Total / US total` and the
  share of non-manual sources that are OK. A milestone needs at least 90 %.
- Opening `site/index.html` straight from disk (`file://`) does not work:
  browsers block the page from loading `data/*.json`. Use the `http.server`
  command above.
- A local full run rewrites `site/data/` and `state/`, which the daily
  workflow also commits. To avoid merge conflicts, `git pull` first, and
  throw away local data you do not want to push with
  `git restore site/data state`.
- Optional environment variables: `SEMI_JOBS_REPO_URL` (the repo URL in the
  User-Agent; the workflow sets it) and `SEMI_JOBS_SITE_URL` (the site link in
  `feed.xml`; default `https://<owner>.github.io/<repo>/` derived from the repo
  URL).

## Adding or removing a company

Everything tracked is in `config/companies.yaml`; the comment at the top of
that file is the reference. Every entry has `name`, `category`
(`chipmakers | equipment_eda | packaging_test | startups`), `platform`,
`careers_url` (shown on the site) and an optional free-text `note`.

Per platform:

```yaml
# Workday: read the values from https://<tenant>.<wdN>.myworkdayjobs.com/<site>
- name: KLA
  category: equipment_eda
  platform: workday
  host: kla.wd1.myworkdayjobs.com     # some hosts have no wdN, e.g. nxp.myworkdayjobs.com
  tenant: kla
  site: [Search, UR]                  # one site, or a list merged and deduped by requisition id
  careers_url: https://kla.wd1.myworkdayjobs.com/Search
  # facets: optional, narrows a site shared by several companies. Descriptors are
  # the filter labels shown on the site; if one is missing the company FAILS.
  # facets: {hiringCompany: ["Samsung Austin Semiconductor, LLC."]}

# Greenhouse / Lever / Ashby / SmartRecruiters: the board slug
- name: Lightmatter
  category: startups
  platform: greenhouse                # greenhouse | lever | ashby | smartrecruiters
  slug: lightmatter                   # job-boards.greenhouse.io/<slug>, jobs.lever.co/<slug>, jobs.ashbyhq.com/<slug>
  careers_url: https://job-boards.greenhouse.io/lightmatter
  # region: eu                        # Lever only, for boards on jobs.eu.lever.co

# auto: try Greenhouse, then Lever, then Ashby for each slug; first board with postings wins
- name: Some Startup
  category: startups
  platform: auto
  slugs: [somestartup, some-startup]
  careers_url: https://somestartup.com/careers

# manual: shown as a link, never scraped
- name: Amkor Technology
  category: packaging_test
  platform: manual
  careers_url: https://amkor.com/careers/
  note: why it is manual and when it was checked
```

`auto` saves what it found in `state/resolved_sources.json` (so it is not
re-probed daily) and shows it in the status panel's Source column, e.g.
`auto → ashby/cerebras`. Check that the board really is that company (short
slugs can belong to someone else), then pin it: change the entry to
`platform: ashby` and `slug: cerebras`.

After adding or changing an entry:

```
python -m scraper --validate --only "NAME"   # must say OK, with a sensible US total
python -m scraper --only "NAME"              # writes its postings into site/data/
```

then commit `config/companies.yaml` (and, if you ran it, `site/data/` and
`state/`) and push.

**Removing** a company: delete its entry, or set it to `platform: manual` to
keep it as a link. On the next run its postings leave the site; its history in
`state/seen.json` is kept but no longer shown.

## Editing keywords

All classification rules are in `config/filters.yaml` (the comment at its top
explains the order the rules are applied). Terms are plain text, matched on
the job title, case-insensitive, with word boundaries (`intern` does not match
"International"); a space or hyphen in a term matches any run of spaces and
hyphens. Quote terms YAML would read as something else (`"yes"`, `"on"`, a bare
number).

| Key | What it does |
|---|---|
| `role_groups.A.include`, `role_groups.B.include` | Title terms that tag a posting A or B |
| `exclude` | A title with any of these is dropped (technician, sales, field service, ...) |
| `software_like` | Dropped too, unless the title also has a strong A/B term |
| `software_like_weak_terms` | A/B terms that do not rescue a software-like title (package, packaging, assembly, reliability, metrology, yield, defect) |
| `intern_patterns` | Title terms that make a posting an Intern |
| `new_grad_patterns` | Title terms that add the New grad tag |
| `general_engineering.keep_if_title_has` / `drop_if_title_has` | Which intern / new-grad postings with no A/B term are kept as General engineering |
| `other_type_patterns` | Employment types (not titles) shown only under "All": part-time, contract, temporary, ... |
| `location.*` | US filter: US markers, state codes and names, non-US countries, regions and cities, `us_cities` (city → state) |

Every run classifies every listed posting again, so a change applies on the
next run (`python -m scraper` locally, or a manual workflow run). Postings
that start matching get `first_seen` = that day; when their platform gives no
posted date they show as New for a week. After editing, run
`python -m pytest -q tests/test_classify.py`; the title and location tables
from the spec are tests there.

## Triggering a refresh

- **Daily:** the workflow runs at 11:17 UTC (about 6–7 AM US Eastern).
- **By hand:** on GitHub, **Actions → update → Run workflow** (branch `main`).
  It runs the tests, scrapes, commits `site/data/` and `state/` as
  `data: YYYY-MM-DD`, and redeploys. Or with the GitHub CLI:
  `gh workflow run update.yml`.
- **Pushing to `main`** runs the tests and redeploys the data already in the
  repo. It does not scrape.

The site shows the time of the last update. If it is older than 48 hours, the
header says the daily update may have failed: check the Actions tab.

## Reading the status panel

The **Sources & status** section at the bottom of the page (from
`site/data/status.json`):

- **Summary line:** how many scraped sources are OK, how many failed, how many
  have not run yet, how many companies are manual links, and when the data was
  generated.
- **Status:** ✓ OK; ✗ Failed (click it to read the error); – not run yet. A
  failed company's earlier postings stay listed and are not closed. Common
  errors: an HTTP status (site down or blocked), `WorkdayIncomplete` (paging
  could not reach every posting), `source returned 0 postings (had N open)`
  (see the 0-postings guard below), a missing Workday facet descriptor.
- **Company:** links to its careers page.
- **Source:** platform and site or slug, e.g. `workday · External`,
  `greenhouse/lightmatter`, `auto → ashby/cerebras`.
- **Full-time / Intern / Other / New:** postings of that company on the site
  now.
- **US / total:** US (or unknown-location) postings fetched / all postings the
  source reported, in every country.
- **Last success:** last successful run (hover for the last attempt).
- **Manual companies** are listed as links under the table.

The same data is in `status.json`; `closed.json` lists postings closed in the
last 30 days and `feed.xml` is an RSS feed of new postings.

## The site

- Tabs Full-time, Intern, All. Their counts follow the active filters. "Other"
  (part-time, contract, temporary) appears only under All.
- Filters: search (title, company, location), company, company type, role
  group, state (including "Unknown / remote"), New only, New grad only, posted
  within 7 / 30 days, and in the Intern tab a toggle for General engineering
  internships.
- **New** = posted in the last 7 days, or first seen in the last 7 days when
  the posted date is unknown.
- **Shareable URLs.** Non-default filters go in the query string:

  | Key | Values |
  |---|---|
  | `tab` | `fulltime` (default), `intern`, `all` |
  | `q` | search text |
  | `company` | company name; repeat for several |
  | `category` | `chipmakers`, `equipment_eda`, `packaging_test`, `startups` |
  | `group` | `A`, `B`, `GE` (General engineering); repeat for several |
  | `state` | two-letter code, or `none` for unknown / remote |
  | `new`, `newgrad` | `1` |
  | `days` | `7` or `30` |
  | `ge` | `0` hides General engineering internships |
  | `sort` | `posted` (default), `company`, `title` |

  Example: `?tab=intern&group=B&state=AZ`.
- **localStorage** (per browser, never sent anywhere):
  `semi-jobs:filters:v1` remembers the last filters (a link with filters in
  the URL wins), including the personal "saved only" / "hide applied" choices,
  which are never put in the URL; `semi-jobs:marks:v1` holds the Saved /
  Applied marks per job.

## GitHub automation

`.github/workflows/update.yml`, one workflow:

- Triggers: `schedule` (`17 11 * * *` UTC), `workflow_dispatch`, `push` to
  `main`.
- Scheduled and manual runs: check out → Python 3.12 with pip cache → install
  → `pytest` → `python -m scraper` → commit `site/data/` and `state/` if they
  changed (as `github-actions[bot]`, message `data: YYYY-MM-DD`) → upload
  `site/` as the Pages artifact → deploy.
- Push runs: tests, then deploy the data already in the repo.
- If the scrape step crashes or passes its 22-minute limit, nothing is
  committed, whatever it half-wrote in `site/data/` and `state/` is thrown
  away (`git checkout` + `git clean`), the previous data is deployed, and the
  run ends red so GitHub emails you. (Individual company failures do not do this; they only
  show in the status panel.)
- `permissions: contents: write, pages: write, id-token: write`;
  `timeout-minutes: 30`. No secrets.
- One `concurrency` group with `cancel-in-progress: false` and `queue: max`:
  runs wait in line first in, first out (up to 100 pending), and a running
  scrape is never cancelled. Without `queue: max`, GitHub keeps only one
  pending run per group and a newer one cancels it, so a push during a scrape
  could drop a queued scheduled run
  ([workflow syntax → concurrency](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#concurrency)).
- Checkout uses `ref: ${{ github.ref }}`, i.e. the branch tip when the job
  starts rather than the commit that triggered it, so a run that waited behind
  a scrape builds on (and deploys) that scrape's data commit. If the data push
  is still rejected, it rebases and retries, three attempts in all.
- The workflow sets `SEMI_JOBS_REPO_URL` to the repo URL so the User-Agent
  names the real repo. For a custom domain, add a repository variable
  `SEMI_JOBS_SITE_URL` (Settings → Secrets and variables → Actions →
  Variables); it is only used for links in `feed.xml`.
- Actions used (latest major versions on 2026-12-22, from each action's
  GitHub releases page): `actions/checkout@v7`, `actions/setup-python@v7`,
  `actions/configure-pages@v6`, `actions/upload-pages-artifact@v5`,
  `actions/deploy-pages@v5`.

**No loop on the bot's own commits.** The data commit is pushed with the
built-in `GITHUB_TOKEN`, and GitHub does not start workflow runs for events
caused by `GITHUB_TOKEN` (except `workflow_dispatch` / `repository_dispatch`;
[Events that trigger workflows](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)).
As a second guard, a push whose head commit message starts with `data: `
skips the build.

**Setting it up (once):** create the public repo `semi-jobs`, push, then turn
on Pages with the workflow as its source:
`gh api -X POST repos/<owner>/semi-jobs/pages -f build_type=workflow`, or
Settings → Pages → Source → **GitHub Actions**. Until Pages is on, the
"Configure Pages" step fails. Then run the workflow once by hand. Deploys are
accepted from `main` only (the default `github-pages` environment rule).

### Keeping the daily schedule alive

GitHub's rule (checked 2026-12-22): *"In a public repository, scheduled
workflows are automatically disabled when no repository activity has occurred
in 60 days."*
([Disabling and enabling a workflow](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/disable-and-enable-workflows);
the same sentence is in
[Events that trigger workflows → schedule](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows).)
GitHub does not define "repository activity".

What keeps it running here:

1. **The daily data commit.** `status.json` carries the run time, so every
   successful scrape changes it and the bot pushes a commit every day. Pushed
   commits are the usual meaning of repository activity, but GitHub does not
   say in writing that commits made by `github-actions[bot]` count.
2. **A keepalive job**, because of that gap. On scheduled runs only, a small
   job with just `actions: write` permission calls the documented REST API
   [Enable a workflow](https://docs.github.com/en/rest/actions/workflows#enable-a-workflow)
   (`PUT /repos/{owner}/{repo}/actions/workflows/update.yml/enable`). It is
   `continue-on-error`, so it can never fail the run. That re-enabling keeps
   the timer from running out is reported by users
   ([community discussion 86087](https://github.com/orgs/community/discussions/86087)),
   not documented by GitHub. Third-party keepalive actions that make dummy
   commits were avoided.
3. **If it is disabled anyway**, GitHub emails the owner. Open **Actions →
   update → Enable workflow** (or `gh workflow enable update.yml`), then run it
   by hand.

## Design decisions

Decisions made while building, that change what you see:

**Workday**
- **2000 cap.** Some tenants (NVIDIA, Applied Materials) report `total`
  exactly 2000 and past offset 2000 serve page one again. Such a query is split
  by another facet (job family, time type, ...) and each part is paged. The
  real size is estimated from the largest sum of a non-location facet.
- **WorkdayIncomplete fails safe.** If paging and splitting still miss more
  than a page of postings, the company is marked failed instead of closing the
  postings it could not reach.
- **US filter.** The country facet is found by its descriptor ("United States
  of America"), searched recursively because tenants name and nest it
  differently. Tenants without one (Micron, Lumentum, Intel, Broadcom) are
  paged completely and filtered by location text.
- **Samsung** uses the shared `Samsung_Careers` site narrowed by the
  `hiringCompany` facet "Samsung Austin Semiconductor, LLC.". If that label
  disappears the company fails rather than silently listing every Samsung
  entity. This is deliberate: fix the label in companies.yaml.
- **NXP** is on `nxp.myworkdayjobs.com` (no `wdN`); the spec's `nxp.wd3`
  guess returned HTTP 422.
- **KLA** merges `Search` and `UR` (university recruiting), deduped by
  requisition id.

**History**
- **0-postings guard.** A successful fetch that lists 0 postings while the
  company still has open postings counts as failed ("source returned 0
  postings (had N open); nothing closed") until it happens 3 runs in a row.
  A drop below 30 % of the last good run only logs a warning.
- **Details are fetched once per posting.** Detail requests (exact posted
  date, time type, extra locations) are made only for postings whose list
  data matches, only the first time, and cached in `state/seen.json`. If the
  details show the posting does not match after all, a small "details
  checked" entry is kept so it is not fetched again.
- **Only matching postings are stored.** `state/seen.json` holds postings that
  passed the US and role filters (plus those details-checked entries), not
  every posting of every company. A posting that stops matching leaves the
  site without being marked closed.
- **New** = posted 0–7 days ago. With no posted date, first seen 0–7 days ago,
  except on a company's first-ever run (baseline) or when the platform says
  "Posted 30+ Days Ago". So the first run does not mark everything new.
- Closed postings stay 30 days in `closed.json`; state entries closed more than
  180 days ago are pruned.

**Classification**
- **Location.** A structured country from the platform wins (Workday facet,
  Lever `country`, Ashby `addressCountry`). Otherwise a location string is
  split on `;`, `|`, ` / ` and ` or `, and each part is judged: a job is US if
  any part is US, not US only if every part is not US. A mix of non-US and
  unknown parts is kept as uncertain (unless the platform's country says
  otherwise). Remote / "Multiple Locations" are kept and flagged uncertain.
  `location.us_cities` fills the state when only a city is given
  ("Chandler" → AZ); names also used abroad (San Jose, Portland, ...) only fill
  the state of a job already known to be US.
- **software_like weak terms.** A software/firmware/verification title is
  rescued only by a strong A/B term. Package, packaging, assembly,
  reliability, metrology, yield and defect are weak, because software titles
  use them in another sense ("Software Engineer, Fleet Reliability").
- Exclusions were extended with business management / development /
  operations.

**Sources**
- **Lever**: 1 s between requests (robots.txt `Crawl-delay: 1`).
- **SmartRecruiters is disabled.** `api.smartrecruiters.com/robots.txt`
  disallows everything for all agents except LinkedInBot. Per the ground
  rules the adapter refuses to run until `ROBOTS_APPROVED = True` is set in
  `scraper/sources/smartrecruiters.py`, which needs the owner's approval. No
  company uses it today (Bosch would).
- **Startups** were resolved once and pinned to their platform and slug.
  Atomic Semi is now **Fab2** (`ashby/fab2`). Dropped: **Frore Systems** (no
  careers page found) and **xMEMS** (email-only careers page). **Ayar Labs**
  is manual (jobs embedded from Paycor, no public feed).
- Own career sites (Amkor, TSMC, TI, AMD, Lam, Qualcomm, ASML, Synopsys) are
  manual links until phase 2 adapters exist.

**Site**
- Tab counts follow the active filters (the header shows the overall totals).
- Rows render 100 at a time ("Show more"); the search is debounced.
- All data is inserted as text, never as HTML.
