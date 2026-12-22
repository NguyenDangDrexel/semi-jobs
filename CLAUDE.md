# semi-jobs: notes for future sessions

Scraper + static site listing US semiconductor job openings (full-time and
intern) in two role groups: A Process/Device/MEMS, B Thermal/CFD/Packaging.
Full build spec: ../SCRAPER_SPEC.md. Lessons: ../LESSONS.md.

## Commands (from this folder; on Windows use .venv\Scripts\python)
- `.venv/Scripts/python -m pytest -q` — offline tests
- `.venv/Scripts/python -m scraper --validate` — first page of every source
- `.venv/Scripts/python -m scraper --only Micron` — one company
- `.venv/Scripts/python -m scraper [--no-details]` — full run, writes site/data/ and state/
- `.venv/Scripts/python -m http.server 8000 -d site` — preview the site

## Architecture (data flows top to bottom)
- `config/companies.yaml` — what to track (single source of truth).
- `config/filters.yaml` — keywords and patterns for classification.
- `scraper/http.py` — HttpClient: UA, 0.5 s/host rate limit, 30 s timeout,
  3 retries on 429/5xx. ALL network access goes through it.
  `MAX_PARALLEL_HOSTS = 4` is applied by the pipeline.
- `scraper/models.py` — `Job` (one posting, unclassified) and `FetchResult`.
- `scraper/sources/<platform>.py` — adapters. Contract in
  `scraper/sources/__init__.py`: `fetch(company, http) -> FetchResult`,
  `validate(company, http) -> FetchResult`, optional
  `fetch_details(company, job, http) -> dict` and `apply_details(job, details)`.
  Adapters never classify.
- `scraper/classify.py` — US filter, state, role groups, job type, tags.
- `scraper/store.py` — `state/seen.json`: first_seen, last_seen, closed_on,
  cached details, last exported record; baseline handling; retention.
- `scraper/export.py` — writes `site/data/jobs.json`, `status.json`,
  `closed.json`, `feed.xml`.
- `scraper/pipeline.py` — `run(companies, http, today, root, details=True) -> dict`:
  fetches companies in parallel (≤4 hosts), catches each company's error,
  details for new matching jobs, classify, store update, export.
- `scraper/__main__.py` — CLI (argparse): loads companies.yaml, `--validate`,
  `--only NAME` (case-insensitive), `--no-details`; calls pipeline.run.
- `site/` — index.html, app.js, style.css; vanilla JS, no build step.

## Adding a company
Add an entry to config/companies.yaml (see the schema at the top of that
file), run `python -m scraper --validate`, then `--only NAME`.
