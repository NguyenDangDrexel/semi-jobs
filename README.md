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
filters. The owner's laptop runs the scraper once a day (a Windows Scheduled
Task) and pushes the new data; GitHub Actions then tests and publishes the
site with GitHub Pages. The site stays public at
https://nguyendangdrexel.github.io/semi-jobs/. Why the scrape is not on
GitHub: see [Daily update on the laptop](#daily-update-on-the-laptop).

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
  laptop update commits. To publish a refresh, run
  `scripts\daily_update.ps1` instead of a bare `python -m scraper` (see
  [Triggering a refresh](#triggering-a-refresh)). Data from a bare run that
  you do not want to push: `git restore site/data state`. The daily update
  throws away uncommitted changes in those two folders before it starts
  anyway (it rewrites them).
- Optional environment variables: `SEMI_JOBS_REPO_URL` (the repo URL in the
  User-Agent) and `SEMI_JOBS_SITE_URL` (the site link in `feed.xml`; default
  `https://<owner>.github.io/<repo>/` derived from the repo URL).
  `scripts\daily_update.ps1` sets both.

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
next run (`python -m scraper` to try it locally; `scripts\daily_update.ps1`
or the next daily run to publish it). Postings
that start matching get `first_seen` = that day; when their platform gives no
posted date they show as New for a week. After editing, run
`python -m pytest -q tests/test_classify.py`; the title and location tables
from the spec are tests there.

## Triggering a refresh

- **Daily:** the scheduled task "semi-jobs daily update" on the laptop, at
  07:00 local time (or as soon as the laptop is on and you are logged in, if
  it missed 07:00). See [Daily update on the laptop](#daily-update-on-the-laptop).
- **By hand, on the laptop** (PowerShell, from the `semi-jobs` folder):

  ```powershell
  Start-ScheduledTask -TaskName "semi-jobs daily update"   # same as the daily run, hidden
  # or, visible in this window:
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\daily_update.ps1
  # a second scrape on a day that already has its "data: <today>" commit:
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\daily_update.ps1 -Force
  ```

  It pulls, scrapes, commits `site/data/` and `state/` as `data: YYYY-MM-DD`
  and pushes; the push redeploys the site. Without `-Force` it does nothing
  if today's data commit already exists.
- **Pushing to `main`** (any commit, including the laptop's data commits)
  runs the tests and deploys what is in the repo.
- **On GitHub, Actions → update → Run workflow** (or
  `gh workflow run update.yml`) only redeploys the data already in the repo.
  It never scrapes.

The site shows the time of the last update. If it is older than 48 hours, the
header says the daily update may have failed: check `logs\daily_update.log`
on the laptop (and the Actions tab if the data commit was pushed but the site
did not change).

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
- **Export my marks** (footer button): downloads
  `semi-jobs-marks-YYYY-MM-DD.json`, the job IDs you marked Saved or Applied
  in this browser. The file is built in the page: no network request is
  made and nothing leaves the browser. Import it in the tracker
  (Settings → Import marks from the public site).
- **Tracker mode** appears only when the page is served by
  `python -m apptracker` on your own computer (127.0.0.1); it runs only
  locally and never on the public site, which makes no tracker requests.
  See [Tracker](#tracker).

## Tracker

A private application tracker for this job list. For each job you can set a
status (Saved, Applied, Assessment, Interview, Offer, Rejected, Withdrawn,
No response) and, when you apply, keep the job description and the exact CV
you sent. It runs only on your own computer: `python -m apptracker` starts a
small local server at `http://127.0.0.1:8766/` (or the next free port) that
shows this same site with the tracker added. The public site never shows any
of it.

**Your personal data never goes into the repo.** Applications, CVs, job
descriptions and notes live in your data folder (`Documents/JobApplications`,
or the folder you choose), which must be outside this repo; the tracker
refuses a folder inside it. Its settings and search index live in your
user's app-data folder (`%LOCALAPPDATA%\apptracker` on Windows,
`~/Library/Application Support/apptracker` on macOS). None of it is ever
committed, pushed or published, and the tracker never writes to `site/data/`
or `state/`.

### Installing

Once, in the repo folder, with the venv from [Running locally](#running-locally):

| | Windows | macOS |
|---|---|---|
| Install | `.venv\Scripts\python -m pip install -r requirements.txt -r requirements-tracker.txt` | `.venv/bin/python -m pip install -r requirements.txt -r requirements-tracker.txt` |
| Make the launcher runnable | nothing to do | `chmod +x "Start Tracker.command"` |

### Starting it

- **Double-click the launcher:** `Start Tracker.bat` on Windows,
  `Start Tracker.command` on macOS (the first time, macOS may ask you to
  confirm: right-click it, then Open). It uses the repo's `.venv` when there
  is one, starts the tracker and opens your browser. If the tracker
  requirements are missing, it says so and shows the `pip install` command;
  on any error the window stays open so you can read it.
- **Or from a terminal:** `python -m apptracker` (with the venv active).
  Options: `--port N`, `--no-browser`, and `--data-folder PATH` (that folder
  for this run only).
- Keep the launcher window open while you use the tracker. Closing the
  browser tab does not stop it; see [Quitting](#quitting).

The top bar shows **Jobs**, **My applications** (with a count), **CVs** and
**Settings**, the note "Tracker mode · only on this computer", and **Quit**.

### First run

The dialog **"Welcome: set up the tracker"** asks for:

- **Data folder:** where your applications are kept. The suggestion is
  `Documents/JobApplications`; choose another folder if you like. If it is
  in OneDrive, Dropbox or Google Drive, it syncs, and you can read the phone
  report there (see [On your phone](#on-your-phone)).
- **Your published job site (confirm or correct):**
  `https://nguyendangdrexel.github.io/semi-jobs/`, used only by "Load from
  my published site" (see [Settings](#settings)).

Click **Save and continue** (or **Not now** to look around first). The tour
**"How the tracker works"** follows; close it with **Got it**, and open it
again any time with Settings → Help → **Show the tour**.

If the data folder goes missing later (renamed, moved, or not synced yet),
the tracker never starts a new empty one in its place. It says "The data
folder … is missing" and offers **Fix the data folder**, which opens the
same dialog so you can choose the folder's new location. If the folder comes
back where it was (for example once OneDrive has synced), reload the page
and the tracker uses it again.

The job list comes from the main `semi-jobs` checkout's
`site/data/jobs.json`, which the daily scrape refreshes every morning.

### Setting a status

In **Jobs**, every row of the Full-time, Intern and All tables has a status
dropdown (empty means not tracked). Every change is saved with the date and
time in the application's history.

- **Saved** creates the application and fetches the job description right
  away, because postings often close before you apply. If that fails, the
  application is still created and marked **JD missing**, with Fetch and
  Paste buttons.
- **Applied** opens the Applied panel (next section).
- **Interview** asks for an optional date and time; it shows in Needs
  attention and in the calendar export.
- Extra filters: **Hide jobs I've applied to**, **Only tracked jobs** and
  status. The public site's own Saved/Applied marks and their filters are
  hidden in tracker mode, so there is only one system.

### Applying

Choose **Applied** on the job's row. In the Applied panel:

1. **Check the job description.** It is fetched for Workday, Greenhouse,
   Lever and Ashby postings (or shown, if it was saved at Saved time).
   Correct it if needed. For other companies, or when the fetch fails,
   paste it into the box.
2. **Drop your CV** on the panel ("Drop your CV here (and a cover letter,
   if any)"), or use **Choose files…**: PDF, Word (.docx, .doc), RTF, ODT,
   TXT or Markdown, up to 20 MB. The file is copied; your original is never
   moved or changed. If you used the same file before, the panel says so
   ("Same CV as used for 4 other applications"). Add a cover letter or
   other files the same way and pick their type.
3. Fill in the date applied (today by default) and, if you like, notes, a
   contact and a follow-up date.
4. **Save**, or Ctrl+Enter (Cmd+Enter on a Mac).

Each application becomes a normal folder in your data folder,
`applications/<date>_<company>_<title>_<id>/`, with `application.json`, the
job description (`job_description.md`) and the copied files (`cv - <your
file name>`). It stays when the posting closes.

### My applications and Needs attention

**My applications** lists every tracked job: date applied, company, title,
status, CV used, follow-up, and a "Posting closed" badge when the posting
is gone. Click a column to sort (newest applied first by default), filter
by status and dates, and see the counts per status at the top.

**Needs attention** is shown first:

- follow-ups due today or earlier;
- Applied or Assessment with no change for 21 days (change the number in
  Settings), each with **Mark No response** and **Snooze 7 days**;
- interviews in the next 7 days;
- saved jobs whose posting closed.

Click an application to open it: job description (with Copy), CV preview,
history and notes, plus Edit, Open folder, Open CV, Add file and Delete
(Delete moves the folder to `trash/` in the data folder). When a tracked
posting closes and a similar job from the same company appears, it shows
**Possible repost** with **Link to the new posting**; nothing is linked
unless you click it.

**Add manually…** (in My applications) opens "Add an application by hand"
for jobs the scraper does not cover: company and title are required; add
the link, location and pasted job description if you have them, drop the
CV, then **Save** (Ctrl/Cmd+Enter).

### CVs

One row per distinct CV file (the same file used for several applications
is one row), with the columns Name, File, First used, Last used, Used for
and Preview. Type a name such as "CV v3 – packaging" and click **Save
name**; click a row or **Preview** to see the file.

### Search

Type in **Search applications** in My applications. It finds applications
by any word in the company, title, notes or saved job description, and
highlights the matches.

### Settings

- **Data folder:** the folder in use, with **Use the suggested folder**,
  **Open data folder** (opens it in Explorer or Finder) and **Save folder**
  (to switch, see [Moving the data folder](#moving-the-data-folder)).
- **Job list:** "Address of your published job site" with **Save address**,
  and **Load from my published site**, for a computer that does not run the
  daily scrape. It replaces the job list in that tab only; reload the page
  to go back to the local list, and after changing the address.
- **Statuses and reminders:** "Statuses, one per line, in order" with
  **Save statuses** (Saved and Applied must stay; at most 50); "Remind me
  about Applied or Assessment with no change after (days)" with **Save
  days**.
- **Search index and backups:** **Rebuild search index** (if search seems
  out of date; the index is rebuilt from the folders) and **Back up now**,
  which zips the data folder into `backups/` inside it and keeps the last
  10. Copy one elsewhere now and then for a copy that survives losing the
  folder.
- **Export:** **Download CSV** saves `job-applications-YYYY-MM-DD.csv`, one
  row per application (tick "Include the job description text" to add the
  JD). **Export calendar (.ics)** writes `calendar.ics` into the data folder
  with your interviews and follow-ups, for any calendar app. Nothing is sent
  anywhere.
- **Import marks from the public site:** see
  [Importing marks](#importing-marks-from-the-public-site).
- **Help:** **Show the tour**.

### On your phone

The tracker itself stays on your computer. After every change, and when it
starts, it writes `report.html` into the data folder: a read-only page with
Needs attention, your applications by status (company, title, dates,
posting link, CV name) and the saved job descriptions in sections you can
open. If the data folder is in OneDrive, open the OneDrive app on your
phone, go to the data folder and tap `report.html` (Dropbox and Google
Drive work the same way). It holds no CV contents, notes or contacts, and
makes no network requests.

### Moving the data folder

The tracker never moves your files itself. To move them:

1. **Quit** the tracker.
2. Move the whole data folder (with Explorer or Finder) to its new place.
3. Start the tracker again. It says the data folder is missing, because it
   is no longer at the old place. Click **Fix the data folder** and enter the
   new path, or open **Settings → Data folder**, enter it, click **Save
   folder**, then **Use this folder**.

The tracker then reads the applications from the new place and updates its
search index. Before switching, it checks that every application, file and
trash name still fits the 260-character path limit of Windows at the new
location; if some do not, it refuses and says how many are too long, so
choose a shorter path. A folder inside the repo, a folder that contains the
repo, and paths longer than 131 characters are refused too. If you enter a
new path without moving anything, the tracker starts with an empty folder
there and leaves the old one as it was; set the old path again to get back
to it.

### Importing marks from the public site

Saved/Applied marks you made on the public site live only in that browser.
To bring them over:

1. On the public site, click **Export my marks** in the footer. It
   downloads `semi-jobs-marks-YYYY-MM-DD.json`.
2. In the tracker, Settings → **Import marks from the public site**: choose
   that file in "Marks file (.json)".
3. Check the plan, which lists the job ids under "Will be added", "Already
   tracked, left as they are" and "Unknown, not imported".
4. Click **Import N applications**. Existing applications are never changed
   or duplicated.

### Quitting

Click **Quit**, then **Stop the tracker** in "Stop the tracker?" (or
**Cancel**); the page then shows "Tracker stopped". Ctrl+C in the launcher
window works too. Start it again with the launcher or `python -m apptracker`.

### Known limits

- On Python 3.12.1, `html.parser` is very slow on some malformed job pages.
  The JD conversion now runs under a time limit; upgrading to the latest
  Python 3.12 release also helps.
- The tour does not remember that you have seen it (there is no "seen"
  flag).
- Search does not cover the text inside CVs. That is a possible later
  feature, to be asked about first.

### Design notes

- **Data folder default** is `<Documents>/JobApplications`, where Documents
  is the OS's own Documents folder (if that folder is synced, e.g. by
  OneDrive, `report.html` syncs to the phone too). No personal path is
  written in the repo.
- **Refused data folders:** any folder inside a git checkout (this repo, its
  worktree, or any folder with a `.git` in it or above it), any folder that
  *contains* the repo (its parent: backups would zip the code and `.venv`),
  and paths longer than 131 characters. Windows limits full paths to 260
  characters unless long paths are enabled, and the tracker needs up to 128
  characters inside the folder (`trash\<folder>\<file>`); file names are
  shortened to fit the room left. Lengths are counted as Windows counts them
  (UTF-16 units: a character such as "𠜎" counts 2).
- **Delete and remove-file are one rename**, never copy + delete. If Word,
  Acrobat or OneDrive holds a file open, nothing changes and the tracker says
  to close the file and try again.
- **Folder names** are fixed at creation (`<date saved/applied>_<company>_<title>_<id4>`,
  ≤ 60 characters, letters with accents kept, emoji and Windows-forbidden
  characters dropped). Changing the status later does not rename the folder.
- **Posting closed** is only claimed when the job is in `closed.json` or
  missing from a *non-empty* `jobs.json`; a failed or empty job list never
  marks records closed.
- **Snooze** (today + 7 days) hides follow-up, stale and "saved posting
  closed" items; upcoming interviews are never hidden.
- **Repost hint** compares titles word by word, ignoring order, case,
  punctuation, accents and req-id-like tokens (`JR108640`, `R12345`,
  `2026-10432`). "Process Engineer - Photo" vs "... - Etch" is not a match.
- **Marks file** (public site "Export my marks" → tracker "Import marks"):
  `{"version": 1, "marks": {"<job_id>": {"saved": bool, "applied": bool}}}`;
  a `YYYY-MM-DD` string counts as true and becomes the record's date. Import
  never changes existing records and lists unknown job IDs.
- **CSV export** prefixes cells starting with `= + - @` with `'` so a
  spreadsheet does not run them as formulas.
- **Local server** (`python -m apptracker`, T3): binds 127.0.0.1 only, port
  8766 or the next free one. A random token per launch is injected into the
  page and must come back in the `X-Tracker-Token` header on every `/api`
  call (reads too) and every non-GET; it is never put in a URL or cookie, so
  the page fetches files with the header and shows them from Blob URLs. The
  Host header must be `127.0.0.1:<port>` or `localhost:<port>` (DNS
  rebinding), and a non-GET `Origin`, if sent, must be the same origin.
- **No file is served as HTML** from the tracker's origin: PDFs inline as
  `application/pdf`, everything else as a download, always with `nosniff` and
  `Content-Security-Policy: sandbox`. The saved `job_description.html` is
  never served; .docx previews are plain text blocks (mammoth, images dropped).
- **Uploads** are capped while being read (20 MB + 1 MB form overhead): an
  oversized body gets 413 before anything is written. Type = extension
  allow-list + magic bytes.
- **CV text** is read in a separate process with a 20 s limit and stored in
  the local search index. An unreadable or slow file gives a note and never
  fails the save. Search does not cover CV text yet (`/api/search` has no
  `include_cv`): searching CVs is T6, to be asked about first. There is no
  JD-CV keyword match (dropped 2026-12-22).
- **Job descriptions** (scraper/jd.py) are stored as Markdown meant for text
  display or a renderer with HTML off. The text is normalised first, then
  escaped: backslashes, backticks, square brackets, "<", tildes, pipes,
  entities, asterisks and underscores all get a backslash. Links are kept
  only for http(s) and mailto targets, and there are no images. Code stays
  code only when it holds no "<" or square brackets and is not in a table
  cell. A conservative check that does not trust fences or code spans falls
  back to escaped plain text, so even a CommonMark renderer with HTML on
  gets no live HTML. Very deep or costly markup also becomes plain text, and
  markup the parser rejects gives the paste box rather than half a
  description. Search indexes the JD without the escapes.
- **Unexpected errors** (e.g. a file OneDrive holds) are logged with their
  traceback in the tracker's terminal; the page gets a generic JSON 500
  (`code: internal`) with the usual security headers, never the exception
  text, which can hold paths.
- **`report.html`** (phone, TRACKER_SPEC 9.1) is inert: inline CSS, no
  script, no images or fonts, a CSP meta tag with `default-src 'none'`, every
  text escaped, the JD as plain text in `<details>`. Notes, contacts and CV
  contents stay out (only the CV's name). It is rewritten about 1 s after a
  change and on startup, and only when its content changed (hash in a
  trailing comment), so the sync client does not upload it on every start.
- **`--data-folder`** applies to that launch only; it is saved only if you
  then save Settings on a first run.
- **Backups** (`POST /api/backup`, Settings → Back up now): a zip of the data
  folder without `backups/`, in `backups/`; the last 10 are kept. Symlinks
  and directory junctions are skipped (a junction pointing back up the tree
  would recurse); OneDrive cloud-only files are included.
- **Moving the data folder** is never done by the tracker: a copy-then-delete
  across drives or into a sync folder can fail halfway. Settings only
  switches folders, after checking that every name under the current and the
  new folder's `applications/`, `trash/` and `backups/` fits 259 UTF-16 units
  under the new path (`storage.check_move_target`); otherwise it refuses with
  the count (`code: paths_too_long`). A folder that cannot be listed also
  refuses, since a partial list could miss a long name.
- **Launchers** (`Start Tracker.bat`, `Start Tracker.command`) use the repo's
  `.venv` if present (else `py -3`/`python`, or `python3`), check Python
  3.11+ and the tracker requirements before starting, and wait for a key on
  every error. `.gitattributes` checks `.bat`/`.cmd` files out with CRLF
  (cmd.exe mis-reads labels in LF batch files); the .bat also has no labels
  or `goto`, so it works even if an editor saves it with LF. There is no
  desktop shortcut (the spec says to ask first).
- **A missing data folder is never recreated.** The settings record the
  folder the tracker has set up (`data_folder_ready`). If that folder, or
  its `applications/` folder, is gone at startup or while running, the
  tracker reports it as setup_error and writes nothing until it is back or
  a new folder is chosen. Folders are made only by first-run setup, by Save
  folder → Use this folder, by `--data-folder`, and (once) for a settings
  file from before this check whose folder was never opened. If making the
  folders or saving the settings fails, the empty folders just made are
  removed again (`os.rmdir`, never a recursive delete).
- **A stored Pages URL that the current rules refuse** (an older settings
  file, e.g. with `?v=1`) is not fatal: it is ignored, the page's CSP then
  allows only the tracker itself, and setup-state and settings report
  `pages_url_error`. The stored value stays in the file until you save a new
  address.
- **Pages URL rule** (`settings.clean_pages_url`): `https://`, a DNS host
  name (no IP address in any notation, no trailing dot, ASCII only), an
  optional port 1-65535 (443 dropped), a path of `A-Z a-z 0-9 . _ ~ - /` and
  `%XX` with no `.`/`..` segments, no `?`, `#`, `@`, backslash, whitespace
  or control characters; normalised to `https://host[:port]/path/`.
- **Search snippets** of the job description hide Markdown marks
  (headings, list bullets, quotes, emphasis, link URLs); the search itself
  still matches the same text.
- **Untracked → Interview** in one step: `POST /api/applications` accepts
  `interview_at`, so the record starts with one history entry that carries
  the interview time, written in one save (`Store.create_from_job` /
  `create_manual` take `interview_at`).

## Daily update on the laptop

**Why not on GitHub.** On 2026-12-22, from GitHub-hosted Actions runners,
Workday answered HTTP 429 (Too Many Requests) to the very first request for
13 of 17 Workday companies: runners share datacenter IP addresses that
Workday throttles. From this laptop all 26 sources worked. Pushing past a
throttle (more retries, other IPs) would break the ground rules, so the
scrape runs on the laptop and GitHub only tests and hosts. The site link
stays public and unchanged: https://nguyendangdrexel.github.io/semi-jobs/.

**What runs.** A Windows Scheduled Task, **"semi-jobs daily update"**, for
the current user:

- daily at 07:00 local time; **StartWhenAvailable**, so a run missed while
  the laptop was off or asleep starts soon after it wakes or you log in (it
  does not wake the laptop);
- only while you are logged on (it uses your normal git login through the
  `gh` credential helper; the task stores no password), only with a network
  connection, also on battery;
- stopped after 1 hour; a second copy never starts while one is running;
- runs `powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File <repo>\scripts\daily_update.ps1`
  (a console window may flash for a moment).

`scripts\daily_update.ps1`:

It runs unattended, so it only ever publishes data commits:

1. **Refuses** (logs why, exits 1, scrapes and pushes nothing) when the repo
   is not on `main`, a rebase/merge/cherry-pick is in progress, local `main`
   has unpushed commits that are not `data: ...` commits ("unpushed non-data
   commits: ...; push or reset them yourself"), or `scraper/` or `config/`
   have uncommitted changes (half-edited code must not publish data). Push or
   undo your own work first; the next run then goes ahead.
2. If today's `data: YYYY-MM-DD` commit is already in the history, does
   nothing (so a catch-up run after waking does not scrape twice); if data
   commits are waiting to be pushed, pushes them. `-Force` scrapes anyway.
3. Throws away uncommitted changes in `site/data/` and `state/` (left by a
   killed or manual run; the run rewrites them anyway), then
   `git pull --rebase --autostash` (3 tries for network errors; a conflict is
   aborted with `git rebase --abort` and logged).
4. Runs `.venv\Scripts\python.exe -m scraper` with `SEMI_JOBS_REPO_URL` and
   `SEMI_JOBS_SITE_URL` set, killed after 40 minutes. If it crashes or times
   out, `site/data/` and `state/` are restored from the last commit
   (`git checkout HEAD` + `git clean`), nothing is committed and the script
   exits 1. (One company failing is not a crash: it only shows in the status
   panel.)
5. Checks again that the repo is still on `main` with nothing in progress
   (you may have switched branches during the scrape; if so it restores the
   data and exits 1). If `site/data/` or `state/` changed, commits only those
   two paths as `data: YYYY-MM-DD` with your normal git identity and pushes
   local `main` explicitly (`refs/heads/main:refs/heads/main`, never the
   current branch). If the push is rejected: pull with rebase and push once
   more; if it still fails, the commit stays local and the next run pushes
   it.

Before every push (also the one in step 2) it runs `git fetch origin main`
(3 tries; no push if that fails) and then checks the commits local `main`
has that GitHub does not: every one must be titled `data: ...`, none may be
a merge, and together they may change only files under `site/data/` and
`state/`. Otherwise it refuses as in step 1, so a code change cannot be
published under a `data:` title or ride along with a data commit.

The push starts the GitHub workflow, which runs the tests and deploys.

**Requirements.** The laptop must be on, logged in and online at some point
every day. Days it is not, the site keeps the last data (after 48 hours the
header warns that the update may have failed); the next run catches up in one
go. The venv must exist (`.venv\Scripts\python.exe`).

**Tests.** `tests/test_laptop_scripts.py` runs the script (on Windows) against
a temporary repo with a local bare remote and a stub scraper: a normal run,
unpushed non-data commits, a branch switch during the scrape, dirty
`scraper/`, already done today, and a scraper crash. `-RepoRoot`, `-Python`,
`-Remote` and `-Today` exist for those tests.

**Checking it.**

```powershell
Get-Content logs\daily_update.log -Tail 60          # last run (log keeps the last 2000 lines)
Get-ScheduledTaskInfo -TaskName "semi-jobs daily update"   # LastRunTime, LastTaskResult, NextRunTime
```

`LastTaskResult` 0 = done or skipped, 1 = failed (see the log),
267011 = never run yet. The task is also listed in the Task Scheduler app
(Task Scheduler Library).

**Installing, moving, removing** (PowerShell, from the `semi-jobs` folder; no
administrator rights needed):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_task.ps1            # 07:00
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_task.ps1 -At 06:30  # other time
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\uninstall_task.ps1
```

Installing again replaces the task. The task holds the script's full path:
after moving or renaming the repo folder, run `install_task.ps1` again.

## GitHub automation

`.github/workflows/update.yml`, one workflow. It never scrapes and never
commits.

- Triggers: `push` to `main` (code changes and the laptop's `data:` commits)
  and `workflow_dispatch` (redeploy by hand). No `schedule`.
- Steps: check out → Python 3.12 with pip cache → install → `pytest` →
  upload `site/` as the Pages artifact → deploy. Failing tests stop the
  deploy; the previous site stays up.
- `permissions: contents: read, pages: write, id-token: write` (nothing is
  pushed from GitHub any more); `timeout-minutes: 30`. No secrets.
- One `concurrency` group with `cancel-in-progress: false` and `queue: max`:
  runs wait in line first in, first out (up to 100 pending) instead of a
  newer pending run cancelling an older one
  ([workflow syntax → concurrency](https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax#concurrency)).
- Checkout uses `ref: ${{ github.ref }}`, i.e. the branch tip when the job
  starts rather than the commit that triggered it, so a run that waited in
  the queue deploys the newest data.
- **Data commits deploy.** The laptop pushes with your own credentials, and
  such pushes start workflows (only pushes made with the built-in
  `GITHUB_TOKEN` do not;
  [Events that trigger workflows](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows)).
  The workflow itself never pushes, so there is no loop, and the old guard
  that skipped `data: ` commits is gone.
- **Manual runs only redeploy.** There is deliberately no "scrape on GitHub"
  option: from runners most Workday companies fail with 429, and a scrape
  there would race the laptop's pushes.
- Actions used (latest major versions on 2026-12-22, from each action's
  GitHub releases page): `actions/checkout@v7`, `actions/setup-python@v7`,
  `actions/configure-pages@v6`, `actions/upload-pages-artifact@v5`,
  `actions/deploy-pages@v5`.

**Setting it up (once):** create the public repo `semi-jobs`, push, then turn
on Pages with the workflow as its source:
`gh api -X POST repos/<owner>/semi-jobs/pages -f build_type=workflow`, or
Settings → Pages → Source → **GitHub Actions**. Until Pages is on, the
"Configure Pages" step fails. Deploys are accepted from `main` only (the
default `github-pages` environment rule). Then install the scheduled task on
the laptop (above).

### Keeping the daily schedule alive

GitHub disables *scheduled* workflows in a public repository after 60 days
without repository activity
([Disabling and enabling a workflow](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/disable-and-enable-workflows)).
That no longer matters here: the workflow has no `schedule` trigger, so the
keepalive job that used to re-enable it was removed. Push-triggered runs are
not affected by that rule.

What keeps the daily update going now is the laptop: the scheduled task must
stay registered (`Get-ScheduledTask -TaskName "semi-jobs daily update"`) and
the laptop must be on and logged in at some point each day. If the task is
gone (new Windows install, repo moved), run `scripts\install_task.ps1` again.

## Design decisions

Decisions made while building, that change what you see:

**Automation**
- **The scrape runs on the laptop, not on GitHub** (since 2026-12-22): from
  Actions runners Workday answered 429 for 13 of 17 companies on the first
  request. The laptop's scheduled task pushes `data: YYYY-MM-DD`; GitHub
  only tests and deploys. Details in
  [Daily update on the laptop](#daily-update-on-the-laptop). This replaces
  the scheduled scrape that SCRAPER_SPEC.md section 11 describes.
- **One scrape per day.** The daily script skips when today's data commit
  exists (a catch-up run after waking must not scrape twice); `-Force`
  overrides it.
- **Manual workflow runs only redeploy**, they never scrape (no input to
  scrape on GitHub: it would mostly fail with 429).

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

**Tracker**: see [Tracker → Design notes](#design-notes).
