"""One scraper run: fetch -> details -> classify -> history -> export.

    run(companies, http, today, root, details=True, *, all_companies=None,
        now=None, rules=None, site_url=None) -> dict

- `manual` companies are not fetched; they are listed in status.json.
- Companies are fetched in a ThreadPoolExecutor with at most
  http.MAX_PARALLEL_HOSTS workers. Companies on the same host (company
  ['host'], or the platform's API host; greenhouse / lever / ashby / auto share
  one group because auto probes all three) run one after another in the same
  worker, so no host is hit by two workers at once.
- Any exception while handling a company marks it failed (status.json shows
  the message) and leaves its stored postings untouched; the run goes on.
- 0-postings guard: a successful fetch that lists 0 postings while the company
  has open stored postings counts as failed ("source returned 0 postings (had
  N open); nothing closed") until it happens EMPTY_RUNS_ACCEPTED (3) runs in a
  row; a run listing < 30 % of the last good run only logs a warning.
- auto's state/resolved_sources.json is pointed at root / "state".
- Cached details (state) are applied with adapter.apply_details before
  classifying. Matching postings with no cached details get
  adapter.fetch_details (when details=True); one failure only skips the
  details of that posting, which is retried next run.
- Partial runs (`--only NAME` passes one company) only update that company:
  other companies keep their postings (from state) in jobs.json and their
  previous status.json entries. Which companies exist is read from
  `all_companies`, else root/config/companies.yaml; companies no longer in
  that file (or now `manual`) are left out of jobs.json.
"""
from __future__ import annotations

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from scraper import classify, export, sources
from scraper.http import MAX_PARALLEL_HOSTS
from scraper.sources import auto as auto_source
from scraper.store import Store, iso_now, sanitize

log = logging.getLogger(__name__)

API_HOSTS = {
    "greenhouse": "boards-api.greenhouse.io",
    "lever": "api.lever.co",
    "ashby": "api.ashbyhq.com",
    "smartrecruiters": "api.smartrecruiters.com",
}
EMPTY_RUNS_ACCEPTED = 3   # consecutive 0-posting runs before "0" is believed
DROP_WARN_RATIO = 0.3     # warn when a run lists < 30 % of the last good run
# `auto` probes Greenhouse, Lever and Ashby, so all four share one worker.
BOARD_GROUP = "boards-api.greenhouse.io+api.lever.co+api.ashbyhq.com"
_BOARD_PLATFORMS = {"greenhouse", "lever", "ashby", "auto"}


def host_key(company: dict) -> str:
    """The host a company's requests go to (grouping key for the workers)."""
    if company.get("host"):
        return str(company["host"]).lower()
    platform = company.get("platform") or ""
    if platform in _BOARD_PLATFORMS:
        return BOARD_GROUP
    if platform in API_HOSTS:
        return API_HOSTS[platform]
    for k in ("api_url", "url", "careers_url"):
        if company.get(k):
            netloc = urlsplit(str(company[k])).netloc.lower()
            if netloc:
                return netloc
    return f"{platform}:{company.get('adapter') or company.get('name')}"


@dataclass
class Outcome:
    company: dict
    ok: bool = False
    error: str | None = None
    info: dict = field(default_factory=dict)
    total: int | None = None
    fetched: int | None = None
    us: int | None = None
    fetched_keys: set[str] = field(default_factory=set)
    matched: dict[str, dict] = field(default_factory=dict)
    details: dict[str, dict] = field(default_factory=dict)
    details_fetched: int = 0
    details_failed: int = 0
    duration_s: float = 0.0

    @property
    def name(self) -> str:
        return self.company["name"]


def _err(exc: BaseException) -> str:
    msg = str(exc).strip()
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


def process_company(company: dict, http: Any, store: Store, rules: classify.Rules,
                    details: bool = True) -> Outcome:
    """Fetch and classify one company. Never raises."""
    out = Outcome(company=company)
    name = company["name"]
    t0 = time.monotonic()
    try:
        adapter = sources.get_adapter(company.get("platform") or "", company)
        result = adapter.fetch(company, http)
        out.info = dict(result.info or {})
        out.total = result.total
        apply_fn = getattr(adapter, "apply_details", None)
        details_fn = getattr(adapter, "fetch_details", None) if details else None
        seen: set[str] = set()
        us = 0
        for job in result.jobs:
            job.source_id = sanitize(str(job.source_id))  # a stable key, never "?"
            key = f"{name}:{job.source_id}"
            if key in seen:
                continue
            seen.add(key)
            cached = store.get_details(key)
            if cached is not None and apply_fn:
                try:
                    apply_fn(job, cached)
                except Exception as exc:  # bad cache entry: use the list data
                    log.warning("%s: cached details not applied for %s: %s", name, key, _err(exc))
            if classify.check_location(job, rules).us is not False:
                us += 1
            cls = classify.classify(job, rules)
            if cls is not None and cached is None and details_fn:
                try:
                    fresh = sanitize(details_fn(company, job, http) or {})
                    if apply_fn:
                        apply_fn(job, fresh)
                    out.details[key] = fresh
                    out.details_fetched += 1
                    cls = classify.classify(job, rules)
                except Exception as exc:
                    out.details_failed += 1
                    log.warning("%s: details failed for %s: %s", name, key, _err(exc))
            if cls is not None:
                out.matched[key] = export.make_record(key, company, job, cls)
        out.fetched_keys = seen
        out.fetched = len(seen)
        out.us = us
        out.ok = True
    except Exception as exc:
        out.ok = False
        out.error = _err(exc)
        out.matched, out.details, out.fetched_keys = {}, {}, set()
        log.error("%s failed: %s", name, out.error, exc_info=True)
    out.duration_s = time.monotonic() - t0
    return out


def _run_group(group: list[dict], http: Any, store: Store, rules: classify.Rules,
               details: bool) -> list[Outcome]:
    return [process_company(c, http, store, rules, details) for c in group]


def _guard_counts(o: Outcome, store: Store) -> None:
    """0-postings guard: a source that suddenly lists nothing is treated as
    failed (nothing closed) until it has done so EMPTY_RUNS_ACCEPTED times in a
    row. Also warns about a sharp drop."""
    name = o.name
    open_now = store.open_count(name)
    if o.fetched == 0 and open_now > 0:
        runs = store.note_empty_run(name)
        if runs < EMPTY_RUNS_ACCEPTED:
            o.ok = False
            o.error = (f"source returned 0 postings (had {open_now} open); nothing closed "
                       f"(empty run {runs} of {EMPTY_RUNS_ACCEPTED})")
            log.warning("%s: %s", name, o.error)
            return
        log.warning("%s: source returned 0 postings %d runs in a row; closing %d postings",
                    name, runs, open_now)
        return
    last = store.last_fetched(name)
    if last and o.fetched is not None and o.fetched < DROP_WARN_RATIO * last:
        log.warning("%s: fetched %d postings, under %d%% of the last good run (%d)",
                    name, o.fetched, round(DROP_WARN_RATIO * 100), last)


def _load_config(root: Path) -> list[dict] | None:
    path = root / "config" / "companies.yaml"
    if not path.exists():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception as exc:
        log.warning("could not read %s (%s); keeping every stored company", path, _err(exc))
        return None
    if isinstance(data, dict):
        data = data.get("companies")
    if not isinstance(data, list):
        return None
    return [c for c in data if isinstance(c, dict) and c.get("name")]


def _roster(root: Path, companies: list[dict],
            all_companies: list[dict] | None) -> list[dict] | None:
    base = list(all_companies) if all_companies is not None else _load_config(root)
    if base is None:
        return None
    run_by_name = {c["name"]: c for c in companies}
    roster = [run_by_name.get(c["name"], c) for c in base if c.get("name")]
    names = {c["name"] for c in roster}
    roster += [c for c in companies if c["name"] not in names]
    return roster


def _previous_status(path: Path) -> list[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = data.get("companies") if isinstance(data, dict) else None
        return [e for e in entries or [] if isinstance(e, dict) and e.get("name")]
    except FileNotFoundError:
        return []
    except Exception as exc:
        log.warning("ignoring unreadable %s: %s", path, _err(exc))
        return []


def run(companies: list[dict], http: Any, today: date, root: Path, details: bool = True, *,
        all_companies: list[dict] | None = None, now: datetime | None = None,
        rules: classify.Rules | None = None, site_url: str | None = None) -> dict:
    """Scrape `companies`, update state/seen.json and write site/data/.

    companies: entries of config/companies.yaml to run now (manual ones are
        only listed in status). all_companies: the whole config, to tell a
        partial run (--only) from removed companies; defaults to reading
        root/config/companies.yaml.
    Returns a summary: {date, generated_at, duration_s, companies: {name: {...}},
        errors: {name: message}, manual: [names], totals: {...}}.
    """
    t_run = time.monotonic()
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    auto_source.configure(root / "state")   # resolved_sources.json follows root
    if rules is None:
        filters = root / "config" / "filters.yaml"
        rules = classify.load_rules(filters) if filters.exists() else classify.default_rules()
    store = Store.load(root / "state" / "seen.json")
    data_dir = root / "site" / "data"

    unique: dict[str, dict] = {}
    for c in companies:
        if isinstance(c, dict) and c.get("name"):
            unique.setdefault(c["name"], c)
    companies = list(unique.values())
    manual = [c for c in companies if c.get("platform") == "manual"]
    active = [c for c in companies if c.get("platform") != "manual"]

    groups: dict[str, list[dict]] = {}
    for c in active:
        groups.setdefault(host_key(c), []).append(c)
    outcomes: dict[str, Outcome] = {}
    if groups:
        workers = max(1, min(MAX_PARALLEL_HOSTS, len(groups)))
        log.info("fetching %d companies on %d hosts with %d workers",
                 len(active), len(groups), workers)
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="fetch") as pool:
            futures = [pool.submit(_run_group, g, http, store, rules, details)
                       for g in groups.values()]
            for fut in futures:
                for o in fut.result():
                    outcomes[o.name] = o

    # History, in config order, from the main thread only.
    summary_companies: dict[str, dict] = {}
    errors: dict[str, str] = {}
    for c in active:
        o = outcomes[c["name"]]
        row: dict[str, Any] = {
            "ok": o.ok, "error": o.error, "platform": c.get("platform"),
            "total": o.total, "fetched": o.fetched, "us": o.us, "matched": len(o.matched),
            "full_time": sum(r["type"] == classify.FULL_TIME for r in o.matched.values()),
            "interns": sum(r["type"] == classify.INTERN for r in o.matched.values()),
            "details_fetched": o.details_fetched, "details_failed": o.details_failed,
            "duration_s": round(o.duration_s, 1),
            "new": 0, "closed": 0, "reopened": 0, "removed": 0,
        }
        if o.ok:
            _guard_counts(o, store)
        if o.ok:
            stats = store.update_company(c["name"], today, o.fetched_keys, o.matched,
                                         o.details, now)
            row.update({k: stats[k] for k in ("new", "closed", "reopened", "removed")})
            log.info("%s: ok, fetched %s, US %s, matched %d (new %d, closed %d) in %.1fs",
                     c["name"], o.fetched, o.us, len(o.matched), stats["new"],
                     stats["closed"], o.duration_s)
        else:
            errors[c["name"]] = o.error or "failed"
        summary_companies[c["name"]] = row
    pruned = store.prune(today)

    # Which companies belong on the site.
    roster = _roster(root, companies, all_companies)
    manual_names = {c["name"] for c in manual}
    if roster is not None:
        manual_names |= {c["name"] for c in roster if c.get("platform") == "manual"}
        keep = {c["name"] for c in roster} - manual_names
    else:
        keep = ({e.get("company") for e in store.jobs.values()}
                | {c["name"] for c in active}) - manual_names
    jobs = store.open_records(today, keep)
    closed = store.closed_records(today, companies=keep)

    # status.json: this run's companies + previous entries for the others.
    status_path = data_dir / "status.json"
    previous = {e["name"]: e for e in _previous_status(status_path)}
    run_by_name = {c["name"]: c for c in companies}
    if roster is not None:
        order = roster
    else:
        order = list(previous.values()) + [c for c in companies if c["name"] not in previous]
    entries = []
    for c in order:
        name = c["name"]
        if name in outcomes:
            o = outcomes[name]
            entries.append(export.company_status(
                run_by_name[name], ok=o.ok, error=o.error, info=o.info, total=o.total,
                fetched=o.fetched, us=o.us, duration_s=o.duration_s,
                last_success=store.last_success(name), last_run=iso_now(now)))
        elif c.get("platform") == "manual" or name in manual_names:
            entries.append(export.company_status(run_by_name.get(name, c), ok=None))
        elif name in previous and roster is None:
            entries.append(previous[name])
        elif name in previous:
            prev = dict(previous[name])
            fresh = export.company_status(c, ok=prev.get("ok"))
            # Config fields come from the current config; results from the last run.
            for k in ("category", "platform", "careers_url"):
                prev[k] = fresh[k]
            entries.append(prev)
        else:
            entries.append(export.company_status(
                c, ok=None, last_success=store.last_success(name)))
    status = export.build_status(entries, jobs, now)

    export.write_all(data_dir, jobs=jobs, closed=closed, status=status, now=now,
                     site_url=site_url)
    store.save()

    ok_rows = [r for r in summary_companies.values() if r["ok"]]
    totals = {
        "companies": len(active),
        "ok": len(ok_rows),
        "failed": len(errors),
        "manual": len(manual),
        "fetched": sum(r["fetched"] or 0 for r in ok_rows),
        "us": sum(r["us"] or 0 for r in ok_rows),
        "matched": sum(r["matched"] for r in ok_rows),
        "new": sum(r["new"] for r in ok_rows),
        "closed": sum(r["closed"] for r in ok_rows),
        "pruned": pruned,
        "exported": len(jobs),
        "exported_new": sum(bool(j.get("is_new")) for j in jobs),
    }
    duration = round(time.monotonic() - t_run, 1)
    log.info("run done in %.1fs: %d/%d companies ok, %d jobs exported (%d new)",
             duration, totals["ok"], totals["companies"], totals["exported"],
             totals["exported_new"])
    return {
        "date": today.isoformat(),
        "generated_at": iso_now(now),
        "duration_s": duration,
        "companies": summary_companies,
        "errors": errors,
        "manual": [c["name"] for c in manual],
        "totals": totals,
    }
