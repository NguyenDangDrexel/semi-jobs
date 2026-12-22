# semi-jobs: notes for future sessions

Scraper + static site listing US semiconductor job openings (full-time and
intern) in two role groups: A Process/Device/MEMS, B Thermal/CFD/Packaging.
Full build spec: ../SCRAPER_SPEC.md. Lessons: ../LESSONS.md. User-facing docs
and design decisions: README.md.

## Commands (from this folder; on Windows use .venv\Scripts\python)
- `.venv/Scripts/python -m pytest -q` — offline tests (test_site.py needs Node, else skips)
- `.venv/Scripts/python -m scraper --validate [--only NAME]` — first page of every source
- `.venv/Scripts/python -m scraper --only Micron` — one company (others keep their data)
- `.venv/Scripts/python -m scraper [--no-details]` — full run, writes site/data/ and state/
- `.venv/Scripts/python -m http.server 8000 -d site` — preview (file:// does not work)
- `.venv/Scripts/python -m apptracker [--no-browser] [--port N] [--data-folder P]` —
  the local application tracker (branch `tracker`; needs requirements-tracker.txt);
  double-click launchers `Start Tracker.bat` / `Start Tracker.command` pass args through
- `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\daily_update.ps1 [-Force]`
  — publish a refresh (scrape + commit + push); or
  `Start-ScheduledTask -TaskName "semi-jobs daily update"`
- `Get-Content logs\daily_update.log -Tail 60`,
  `Get-ScheduledTaskInfo -TaskName "semi-jobs daily update"` — check the daily run

## Architecture (data flows top to bottom)
- `config/companies.yaml` — what to track; schema in its header comment.
- `config/filters.yaml` — every keyword/location rule; rule order in its header.
- `scraper/http.py` — HttpClient: UA with `SEMI_JOBS_REPO_URL`, 0.5 s/host,
  30 s timeout, 3 retries on 429/5xx/connection errors. ALL network access goes
  through it. `MAX_PARALLEL_HOSTS = 4` is applied by the pipeline.
- `scraper/models.py` — `Job` (one posting, unclassified) and `FetchResult`.
- `scraper/sources/<platform>.py` — workday, greenhouse, lever, ashby,
  smartrecruiters (disabled: `ROBOTS_APPROVED = False`), auto. Contract in
  `sources/__init__.py`: `fetch(company, http) -> FetchResult`,
  `validate(company, http) -> FetchResult`, optional
  `fetch_details(company, job, http) -> dict` and `apply_details(job, details)`.
  `platform: custom` loads `sources/<adapter>.py`. Adapters never classify;
  they raise on failure (Workday: `WorkdayIncomplete` when it can't page everything).
  `auto` caches its pick in `state/resolved_sources.json`.
- `scraper/classify.py` — `check_location`, `classify(job) -> Classification | None`.
- `scraper/store.py` — `state/seen.json`: first_seen, last_seen, closed_on,
  cached details, last exported record; baseline; New; 30-day closed; 180-day prune.
- `scraper/export.py` — `site/data/jobs.json`, `status.json`, `closed.json`,
  `feed.xml` (site link: `SEMI_JOBS_SITE_URL`, else derived from the repo URL).
- `scraper/pipeline.py` — `run(companies, http, today, root, details=True) -> dict`:
  groups companies by host (board platforms share one group), ≤4 workers,
  catches each company's error, details only for new matching postings,
  0-postings guard (3 empty runs before closing), store update, export.
- `scraper/__main__.py` — CLI; full run always exits 0 unless it crashes.
- `site/` — index.html, app.js, style.css; vanilla JS, no build step.
  app.js exports its pure helpers for tests/test_site.py (run with Node).
  Footer "Export my marks" (`marksExport`) downloads the localStorage marks
  as the JSON `attention.parse_marks` reads; no request. Tracker mode only
  when `window.TRACKER` is valid (`trackerConfig`): app.js then hides the
  public marks and appends `site/tracker.js`, which calls
  `SemiJobs.attachTracker(ext)` (status column, tracker filters kept in the
  personal filters, never in links). tracker.js: one `api()` wrapper (token
  on every call), views Jobs / My applications / CVs / Settings / detail
  (hash `#tracker/...`, `addView`), Add manually, first-run setup + tour
  (shown once, right after setup), Import marks (plan, then import), a
  DOM-only Markdown renderer (no innerHTML; http(s)/mailto links only, no
  images). "Load from my published site" goes through app.js
  `loadJobsFrom` (no token; the CSP allows the Pages origin saved at page
  load). Pure helpers exported for tests/test_tracker_site.py and
  tests/test_tracker_t5_site.py (Node + a fake DOM).
- `scripts/daily_update.ps1` — THE daily scrape, on the owner's laptop (Windows
  Scheduled Task "semi-jobs daily update", 07:00 local, StartWhenAvailable,
  only when logged on). Publishes only data commits: refuses (exit 1) when not
  on main, a rebase/merge is in progress, origin/main..main has a non-`data: `
  commit, a merge, or any path outside site/data/ + state/ (checked after a
  `git fetch` before every push), or scraper/ or config/ are dirty. Skips if `data: <today>` is in
  HEAD's history (`-Force` overrides; pending data commits get pushed);
  discards uncommitted site/data + state; pull --rebase --autostash;
  `.venv\Scripts\python.exe -m scraper` (40 min limit; crash or timeout ->
  restore site/data + state from HEAD, no commit, exit 1); re-checks it is
  still on main; commits only site/data + state as `data: YYYY-MM-DD` with
  the user's git identity; pushes `refs/heads/main:refs/heads/main` (one pull
  --rebase retry). `-RepoRoot/-Python/-Remote/-Today` are for the tests. Log: `logs/daily_update.log` (gitignored, last
  2000 lines). `scripts/install_task.ps1` / `uninstall_task.ps1` (re)register /
  remove the task. Why on the laptop: Actions runners got Workday 429s for
  13/17 companies (2026-12-22). Checked by tests/test_laptop_scripts.py.
  Do not run the daily script from an agent unless asked: it pushes to main.
- `.github/workflows/update.yml` — push to main + manual dispatch only (no
  schedule, no scrape, no commits): pytest, then deploy site/ to Pages.
  Laptop `data:` pushes deploy (no skip guard). contents: read. Runs queue
  FIFO (`queue: max`) and check out the branch tip.
  Checked by tests/test_workflow.py.

## Tracker (apptracker/, built on branch `tracker`; spec ../TRACKER_SPEC.md)
- Personal data never enters the repo: application folders live in the data
  folder (settings `data_folder`, default `<Documents>/JobApplications`);
  settings.json and index.sqlite3 live in platformdirs user_data_dir
  ("apptracker"), overridable with `APPTRACKER_HOME`. Never write site/data/ or state/.
- `apptracker/storage.py` — `Store(data_folder)`: one folder per application
  with application.json (source of truth), job_description.md/.html, copied
  files (`cv - <orig>`), trash/, backups/. Atomic writes; uploads 20 MB +
  extension allow-list + magic bytes; `resolve_file` only inside the folder;
  `check_data_folder` refuses any folder inside a git checkout, any folder
  containing the repo/main checkout, and paths > `MAX_DATA_FOLDER_LEN` (131,
  Windows 260-char limit). Delete/remove-file are one `os.rename`
  (`move_no_copy`), never copy+delete; a locked file raises `FileInUse`.
  `check_move_target(new_root, sources)` / `paths_too_long`: every name under
  applications/, trash/, backups/ must fit `WIN_MAX_PATH` (wlen) under a new
  data folder (raises `PathsTooLong`; an unlistable folder raises too). The
  tracker never moves the data folder; README "Moving the data folder".
  `create_layout(root)` makes root + applications/, trash/, backups/ and returns
  what it made; `remove_created` removes those again (only while empty) on failure.
  `DataFolderMissing`: a folder set up before is gone; `check_layout` raises it, nothing is recreated.
  tests/conftest.py points `APPTRACKER_HOME` at tmp_path for every test.
- `apptracker/index.py` — `Index(db_path, cv_text_fn=...)`: FTS5 (LIKE
  fallback); `sync(store)` on startup, `index_one` after edits, `rebuild`.
  `md_plain(text)` strips Markdown marks for search snippets only (line breaks kept).
- `apptracker/settings.py` — `load/save/validate`, `default_data_folder()`,
  `main_checkout_root()` (jobs.json is read from the main checkout).
  `data_folder_ready`: the folder the tracker set up; if it is the configured one and has gone missing, it is reported, never recreated.
  `clean_pages_url` is the Pages URL rule (site/tracker.js `pagesUrl` and app.js `pagesBase` mirror it).
- `apptracker/attention.py` — pure: needs_attention, posting_closed,
  repost_candidates, plan_marks_import (marks file format in its docstring),
  csv_rows, ics_text.
- `apptracker/cvtext.py` — CV text extraction for the search index (T2):
  bounded `extract_text`; `extract_text_with_timeout` runs it in a separate
  process. No JD-CV keyword match (dropped 2026-12-22).
- `scraper/jd.py` — `fetch_description(job)`: one posting's description per
  platform as untrusted HTML + escaped Markdown (safety rules in its docstring).
- `apptracker/api.py` — FastAPI app (`create_app(port=, token=, ...)`, T3):
  serves site/ with `window.TRACKER={token, apiBase}` injected (CSP nonce),
  jobs.json/closed.json/status.json read-only from `settings.jobs_dir()`, and
  `/api/*` (route list and shapes in its docstring). `GuardMiddleware`: Host
  127.0.0.1/localhost:<port>, same Origin on non-GET, `X-Tracker-Token` on
  every /api call and non-GET. `Tracker` holds the Store/Index/settings;
  tests inject clock, jd_fetch, cv_extract, opener, report_delay=0.
  POST /api/applications takes `interview_at` (Interview only: one history
  entry, one write via `Store.create_from_job(interview_at=)`). PUT /api/settings with a changed data_folder runs
  `storage.check_move_target` (400 `paths_too_long`).
  `pages_url_error` (setup-state, settings): why a stored Pages URL was ignored (then `pages_url` is ""); shown at the address field.
- `apptracker/report.py` — `<data folder>/report.html` for the phone:
  `build_html` (pure), `generate`, `Debouncer` (1 s; flushed on stop).
- `apptracker/__main__.py` — `python -m apptracker [--port N] [--no-browser]
  [--data-folder P]`: uvicorn on 127.0.0.1 only, prints the URL (never the
  token); stop with Ctrl+C or `POST /api/quit`. Live checks: set
  `APPTRACKER_HOME` and `--data-folder` to temp folders, never the real ones.
- `Start Tracker.bat` / `Start Tracker.command` (repo root): .venv python if
  present, check Python 3.11+ and the requirements, `-m apptracker`, pause on
  errors. .gitattributes: `*.bat`/`*.cmd` eol=crlf; the .bat still has no
  labels/goto (safe with LF too); the .command is LF with the git exec bit. No desktop shortcut (spec: ASK).
- User docs: README "Tracker" (usage first, then Design notes).
- Tests: tests/test_tracker_*.py (tmp_path only, generated sample files);
  test_tracker_privacy.py fails if tracker data is ever tracked by git;
  test_tracker_t5.py: launchers, interview_at on create, move check, README.

## Adding a company
1. Add an entry to config/companies.yaml (workday: host/tenant/site[/facets];
   greenhouse/lever/ashby: slug, lever `region: eu`; auto: slugs; manual:
   careers_url). Add a `note` saying what was checked and when.
2. `python -m scraper --validate --only "NAME"`, then `--only "NAME"`.
3. If a site blocks plain requests or has no public feed: `platform: manual`
   and tell the user. Check robots.txt for any new endpoint first.
4. New platform: new module in scraper/sources/, add it to `PLATFORMS`, a
   sanitized fixture in tests/fixtures/ and parser tests. Update README.
