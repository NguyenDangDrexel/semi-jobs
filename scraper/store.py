"""History of postings: state/seen.json (SCRAPER_SPEC.md section 8).

File layout (one entry per line, keys sorted, so daily git diffs stay small):

    {
    "companies":{
    "Micron":{"baseline_on":"2026-12-22","last_success":"2026-12-22T11:20:05Z"}
    },
    "jobs":{
    "Micron:JR123":{"baseline":true,"closed_on":null,"company":"Micron",
                    "details":{...},"first_seen":"2026-12-22","last_seen":"2026-12-22",
                    "record":{...last exported jobs.json record, without first_seen/is_new...}}
    },
    "version":1
    }

Rules:
- Key `<company>:<source_id>`. Postings that matched the filters (US + role)
  are stored with their `record`. A posting whose details were fetched but
  that does not match is kept as a small entry without `record` (just the
  cached details), so its details are fetched only once. A stored posting
  that is still listed but no longer matches loses its record (it leaves the
  site; it is not closed); without cached details it is removed.
- After a SUCCESSFUL fetch of a company (update_company): matched postings
  get last_seen = today (first_seen on first sight), reappearing ones get
  closed_on cleared, and stored postings no longer listed get
  closed_on = today. A failed company is never passed here, so nothing of it
  changes.
- Baseline: a company with no successful run yet is on its baseline run; the
  postings found then are flagged `baseline` and are "new" only by their
  posted date, so the first run does not mark everything new.
- New = posted 0-7 days ago (a future date is not new). Unknown posted date:
  first_seen 0-7 days ago, unless the posting is from the baseline run or its
  label says "30+ days".
- Per company: baseline_on (first successful run that listed postings),
  last_success, last_fetched (postings listed on the last run that listed any) and
  empty_runs (consecutive runs that listed 0 postings; see pipeline).
- Retention: closed_records() gives postings closed in the last 30 days;
  prune() drops entries closed more than 180 days ago.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Collection, Iterable, Mapping

log = logging.getLogger(__name__)

STATE_VERSION = 1
NEW_DAYS = 7          # posted (or first seen) at most this many days ago -> new
CLOSED_DAYS = 30      # closed.json window
PRUNE_DAYS = 180      # drop entries closed longer ago than this

_THIRTY_PLUS_RE = re.compile(r"30\s*\+")
_SURROGATE_RE = re.compile("[\ud800-\udfff]")


def sanitize(value: Any) -> Any:
    """Replace lone surrogates (e.g. a broken "\\ud83d" JSON escape in a
    title) with U+FFFD in every string of a str / list / dict, so the value
    can always be written as UTF-8."""
    if isinstance(value, str):
        return _SURROGATE_RE.sub("\ufffd", value)
    if isinstance(value, dict):
        return {sanitize(k): sanitize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize(v) for v in value]
    return value


# ---------------------------------------------------------------- helpers

def atomic_write_text(path: str | Path, text: str) -> None:
    """Write text (UTF-8, LF) to a temp file next to `path`, then replace it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        # errors="replace": a stray surrogate never stops a write.
        with os.fdopen(fd, "w", encoding="utf-8", errors="replace", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)  # mkstemp makes 0600; Pages needs world-readable files
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:  # Windows: target briefly open elsewhere
                if attempt == 4:
                    raise
                time.sleep(0.2)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def compact(value: Any) -> str:
    """Stable compact JSON (sorted keys, no spaces, UTF-8 kept)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      default=str)


def dump_map_lines(mapping: Mapping[str, Any]) -> str:
    """A JSON object with one sorted key per line."""
    if not mapping:
        return "{}"
    rows = [f"{json.dumps(k, ensure_ascii=False)}:{compact(mapping[k])}" for k in sorted(mapping)]
    return "{\n" + ",\n".join(rows) + "\n}"


def iso_date(d: date | str | None) -> str | None:
    if d is None:
        return None
    return d if isinstance(d, str) else d.isoformat()


def parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def iso_now(now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------- store

class Store:
    """In-memory view of state/seen.json. Not thread-safe for writes: the
    pipeline reads from worker threads and writes from the main thread."""

    def __init__(self, path: str | Path, companies: dict | None = None, jobs: dict | None = None):
        self.path = Path(path)
        self.companies: dict[str, dict] = companies or {}
        self.jobs: dict[str, dict] = jobs or {}

    # -- load / save
    @classmethod
    def load(cls, path: str | Path) -> "Store":
        path = Path(path)
        if not path.exists():
            return cls(path)
        text = path.read_text(encoding="utf-8")
        if not text.strip():
            return cls(path)
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ValueError(f"{path} is not valid JSON ({exc}); fix or delete it "
                             f"(deleting it starts the history over)") from exc
        if not isinstance(data, dict) or not isinstance(data.get("jobs", {}), dict) \
                or not isinstance(data.get("companies", {}), dict):
            raise ValueError(f"{path}: unexpected layout")
        return cls(path, dict(data.get("companies") or {}), dict(data.get("jobs") or {}))

    def dumps(self) -> str:
        return ("{\n\"companies\":" + dump_map_lines(self.companies)
                + ",\n\"jobs\":" + dump_map_lines(self.jobs)
                + f",\n\"version\":{STATE_VERSION}\n}}\n")

    def save(self, path: str | Path | None = None) -> None:
        atomic_write_text(path or self.path, self.dumps())

    # -- queries (safe from worker threads)
    def is_baseline(self, company: str) -> bool:
        """True until the company has had one successful run."""
        return not (self.companies.get(company) or {}).get("baseline_on")

    def last_success(self, company: str) -> str | None:
        return (self.companies.get(company) or {}).get("last_success")

    def get(self, key: str) -> dict | None:
        return self.jobs.get(key)

    def get_details(self, key: str) -> dict | None:
        entry = self.jobs.get(key)
        return None if entry is None else entry.get("details")

    def company_keys(self, company: str) -> list[str]:
        return [k for k, e in self.jobs.items() if e.get("company") == company]

    # -- updates (main thread)
    def open_count(self, company: str) -> int:
        """Stored postings of a company that are on the site now."""
        return sum(1 for e in self.jobs.values()
                   if e.get("company") == company and e.get("record") and not e.get("closed_on"))

    def last_fetched(self, company: str) -> int | None:
        return (self.companies.get(company) or {}).get("last_fetched")

    def note_empty_run(self, company: str) -> int:
        """Count one more consecutive run that listed 0 postings; returns the count."""
        info = self.companies.setdefault(company, {})
        info["empty_runs"] = int(info.get("empty_runs") or 0) + 1
        return info["empty_runs"]

    def update_company(self, company: str, today: date, fetched_keys: Iterable[str],
                       matched: Mapping[str, dict], details: Mapping[str, dict] | None = None,
                       now: datetime | None = None) -> dict[str, int]:
        """Record one company's SUCCESSFUL fetch.

        fetched_keys: every posting key the source listed today (matched or not).
        matched: key -> record (jobs.json fields except first_seen / is_new) for
            the postings that passed classification.
        details: key -> freshly fetched details to cache (matched or not).
        Returns counts: new, closed, reopened, removed, open.
        """
        today_s = iso_date(today)
        baseline = self.is_baseline(company)
        listed = set(fetched_keys) | set(matched)
        details = details or {}
        stats = {"new": 0, "closed": 0, "reopened": 0, "removed": 0, "open": 0}

        def stub(key: str) -> dict:
            entry = {"company": company, "first_seen": today_s, "last_seen": today_s,
                     "closed_on": None, "baseline": baseline}
            self.jobs[key] = entry
            return entry

        for key, record in matched.items():
            entry = self.jobs.get(key)
            if entry is None or not entry.get("record"):
                stats["new"] += 1           # new on the site
            if entry is None:
                entry = stub(key)
            else:
                if entry.get("closed_on"):
                    if entry.get("record"):
                        stats["reopened"] += 1
                    entry["closed_on"] = None
                entry["last_seen"] = today_s
                entry["company"] = company
            if details.get(key) is not None:
                entry["details"] = details[key]
            rec = {k: v for k, v in record.items() if k not in ("first_seen", "is_new")}
            rec["id"] = key
            entry["record"] = rec
            stats["open"] += 1

        # Details fetched for postings that turned out not to match: remember
        # them so they are not fetched again.
        for key, det in details.items():
            if key in matched or det is None:
                continue
            entry = self.jobs.get(key) or stub(key)
            entry["details"] = det

        for key in self.company_keys(company):
            if key in matched:
                continue
            entry = self.jobs[key]
            if key in listed:          # still listed, does not match (any more)
                entry["last_seen"] = today_s
                entry["closed_on"] = None
                if entry.pop("record", None) is not None:
                    stats["removed"] += 1
                if entry.get("details") is None:
                    del self.jobs[key]
            elif not entry.get("closed_on"):
                entry["closed_on"] = today_s
                if entry.get("record"):
                    stats["closed"] += 1

        info = self.companies.setdefault(company, {})
        if listed:                     # an empty first run is not a baseline
            info.setdefault("baseline_on", today_s)
            info["empty_runs"] = 0
            info["last_fetched"] = len(listed)
        info["last_success"] = iso_now(now)
        return stats

    def prune(self, today: date, days: int = PRUNE_DAYS) -> int:
        """Drop entries closed more than `days` days ago."""
        drop = [k for k, e in self.jobs.items()
                if (c := parse_date(e.get("closed_on"))) and (today - c).days > days]
        for k in drop:
            del self.jobs[k]
        return len(drop)

    # -- outputs
    def is_new(self, entry: dict, today: date) -> bool:
        rec = entry.get("record") or {}
        posted = parse_date(rec.get("posted"))
        if posted is not None:
            return 0 <= (today - posted).days <= NEW_DAYS
        if _THIRTY_PLUS_RE.search(rec.get("posted_label") or ""):
            return False
        if entry.get("baseline"):
            return False
        first = parse_date(entry.get("first_seen"))
        return first is not None and 0 <= (today - first).days <= NEW_DAYS

    def _selected(self, companies: Collection[str] | None):
        for key in sorted(self.jobs):
            entry = self.jobs[key]
            if not entry.get("record"):
                continue
            if companies is not None and entry.get("company") not in companies:
                continue
            yield key, entry

    def open_records(self, today: date, companies: Collection[str] | None = None) -> list[dict]:
        """jobs.json records of open postings (sorted by id), with is_new."""
        out = []
        for key, entry in self._selected(companies):
            if entry.get("closed_on"):
                continue
            rec = dict(entry["record"])
            rec["id"] = key
            rec["first_seen"] = entry.get("first_seen")
            rec["is_new"] = self.is_new(entry, today)
            out.append(rec)
        return out

    def closed_records(self, today: date, days: int = CLOSED_DAYS,
                       companies: Collection[str] | None = None) -> list[dict]:
        """Postings closed in the last `days` days, newest closure first."""
        out = []
        for key, entry in self._selected(companies):
            closed = parse_date(entry.get("closed_on"))
            if closed is None or (today - closed).days > days:
                continue
            rec = dict(entry["record"])
            rec.update(id=key, first_seen=entry.get("first_seen"),
                       last_seen=entry.get("last_seen"), closed_on=entry.get("closed_on"),
                       is_new=False)
            out.append(rec)
        out.sort(key=lambda r: r["closed_on"] or "", reverse=True)  # stable: ids stay sorted
        return out
