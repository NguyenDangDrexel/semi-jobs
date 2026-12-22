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
- `.github/workflows/update.yml` — daily 11:17 UTC + manual: pytest, scrape,
  commit `data: YYYY-MM-DD`, deploy Pages. Push to main: pytest + redeploy, no
  scrape. Runs queue FIFO (`queue: max`) and check out the branch tip; a
  failed scrape restores the committed data before deploying. A keepalive
  job re-enables the workflow (60-day inactivity rule).
  Checked by tests/test_workflow.py.

## Adding a company
1. Add an entry to config/companies.yaml (workday: host/tenant/site[/facets];
   greenhouse/lever/ashby: slug, lever `region: eu`; auto: slugs; manual:
   careers_url). Add a `note` saying what was checked and when.
2. `python -m scraper --validate --only "NAME"`, then `--only "NAME"`.
3. If a site blocks plain requests or has no public feed: `platform: manual`
   and tell the user. Check robots.txt for any new endpoint first.
4. New platform: new module in scraper/sources/, add it to `PLATFORMS`, a
   sanitized fixture in tests/fixtures/ and parser tests. Update README.
