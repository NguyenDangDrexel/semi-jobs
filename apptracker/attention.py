"""Pure tracker logic over records and the scraper's jobs.json / closed.json.

No I/O except read_jobs_file(). Everything else takes plain data and returns
plain data, so the API, report.html and the tests share one implementation.

- index_jobs / read_jobs_file: {job_id: job} from jobs.json or closed.json
- posting_closed / posting_closed_updates: "Posting closed" state per record
- needs_attention: the "Needs attention" list (TRACKER_SPEC 5.3)
- repost_candidates: "Possible repost" hints (never links by itself)
- parse_marks / plan_marks_import: the public site's exported marks
- csv_rows / csv_text: CSV export
- ics_text: .ics calendar of interviews and follow-ups (RFC 5545)

Marks export format (written by the public site's "Export my marks" button,
read by the tracker's "Import marks"):

    {"version": 1,
     "exported_at": "2026-12-22T10:00:00Z",          (optional)
     "marks": {"<job_id>": {"saved": true, "applied": false}, ...}}

`saved` / `applied` are booleans. A "YYYY-MM-DD" string (the date the mark was
set, as the site keeps it in localStorage) is also accepted and counts as true;
that date becomes the record's date. Applied wins over Saved.
"""
from __future__ import annotations

import csv
import io
import json
import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable

from apptracker.storage import parse_datetime, parse_day

STALE_STATUSES = ("Applied", "Assessment")
CLOSED_STATUSES = ("Rejected", "Withdrawn")      # no follow-up reminders for these
INTERVIEW_WINDOW_DAYS = 7
RECENT_CLOSED_DAYS = 14
REPOST_THRESHOLD = 0.85
MARKS_VERSION = 1
MAX_MARKS = 20_000
KIND_ORDER = {"interview_soon": 0, "follow_up_due": 1, "stale": 2, "saved_posting_closed": 3}


# ---------------------------------------------------------------- jobs data

def index_jobs(data: Any) -> dict[str, dict]:
    """{id: job} from parsed jobs.json/closed.json ({"jobs": [...]}).

    Raises ValueError when the shape is wrong, so a broken file is never
    mistaken for "every posting closed".
    """
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise ValueError("jobs file has no 'jobs' array")
    out = {}
    for job in data["jobs"]:
        if isinstance(job, dict) and isinstance(job.get("id"), str) and job["id"]:
            out[job["id"]] = job
    return out


def read_jobs_file(path: str | Path) -> dict[str, dict]:
    with open(path, encoding="utf-8-sig") as f:
        return index_jobs(json.load(f))


# ---------------------------------------------------------------- posting closed

def posting_closed(record: dict, jobs_index: dict | None,
                   closed_index: dict | None = None) -> dict | None:
    """None if the posting is open (or unknown); else {"closed_on": date-or-None}.

    Closed when the job is in closed.json, or missing from a non-empty
    jobs.json. An empty or missing jobs index proves nothing (a failed load
    must not mark everything closed). Manual records are never "closed".
    """
    job_id = record.get("job_id")
    if not job_id:
        return None
    if jobs_index and job_id in jobs_index:
        return None
    closed = (closed_index or {}).get(job_id)
    if closed is not None:
        return {"closed_on": closed.get("closed_on") or record.get("posting_closed_on")}
    if not jobs_index:
        return None
    return {"closed_on": record.get("posting_closed_on")}


def posting_closed_updates(records: Iterable[dict], jobs_index: dict | None,
                           closed_index: dict | None, today: date) -> list[tuple[str, str | None]]:
    """(app_id, new posting_closed_on) for records whose stored value should change.

    Newly closed -> closed.json's closed_on, else today. Reopened -> None.
    """
    out = []
    for rec in records:
        state = posting_closed(rec, jobs_index, closed_index)
        stored = rec.get("posting_closed_on")
        if state and not stored:
            out.append((rec["id"], state["closed_on"] or today.isoformat()))
        elif state is None and stored and rec.get("job_id") and jobs_index \
                and rec["job_id"] in jobs_index:
            out.append((rec["id"], None))
    return out


# ---------------------------------------------------------------- needs attention

def _last_change(rec: dict) -> date | None:
    for entry in reversed(rec.get("status_history") or []):
        d = parse_day(entry.get("at"))
        if d:
            return d
    return parse_day(rec.get("date_applied")) or parse_day(rec.get("created_at"))


def _snoozed(rec: dict, today: date) -> bool:
    until = parse_day(rec.get("snooze_until"))
    return until is not None and today < until


def _item(kind: str, rec: dict, when: str | None, message: str, actions: list[str]) -> dict:
    snap = rec.get("job_snapshot") or {}
    return {"kind": kind, "id": rec["id"], "job_id": rec.get("job_id"),
            "company": snap.get("company") or "", "title": snap.get("title") or "",
            "status": rec.get("status"), "date": when, "message": message, "actions": actions}


def interview_times(rec: dict) -> list[str]:
    """Distinct interview_at values on the record's Interview entries."""
    out = []
    for entry in rec.get("status_history") or []:
        iv = entry.get("interview_at")
        if entry.get("status") == "Interview" and isinstance(iv, str) and iv and iv not in out:
            out.append(iv)
    return out


def needs_attention(records: Iterable[dict], today: date, jobs_index: dict | None = None,
                    closed_index: dict | None = None, stale_days: int = 21) -> list[dict]:
    """Items for the "Needs attention" box, most urgent first.

    Kinds:
    - interview_soon: current status Interview with an interview_at in
      [today, today + 7 days]. Never snoozed.
    - follow_up_due: follow_up date today or earlier (not Rejected/Withdrawn).
    - stale: Applied/Assessment with no status change for >= stale_days.
      Actions: mark_no_response, snooze.
    - saved_posting_closed: status Saved and the posting closed in the last
      14 days (or on an unknown date).
    snooze_until hides follow_up_due, stale and saved_posting_closed until
    that date (Snooze 7 days = today + 7).
    """
    items = []
    horizon = today + timedelta(days=INTERVIEW_WINDOW_DAYS)
    for rec in records:
        status = rec.get("status")
        snoozed = _snoozed(rec, today)

        if status == "Interview":
            for iv in interview_times(rec):
                d = parse_day(iv)
                if d and today <= d <= horizon:
                    items.append(_item("interview_soon", rec, iv,
                                       f"Interview on {iv[:16].replace('T', ' ')}", ["open"]))

        if snoozed:
            continue

        fu = parse_day(rec.get("follow_up"))
        if fu and fu <= today and status not in CLOSED_STATUSES:
            msg = "Follow up today" if fu == today else f"Follow-up was due {fu.isoformat()}"
            items.append(_item("follow_up_due", rec, fu.isoformat(), msg, ["open", "snooze"]))

        if status in STALE_STATUSES:
            last = _last_change(rec)
            if last and (today - last).days >= stale_days:
                days = (today - last).days
                items.append(_item("stale", rec, last.isoformat(),
                                   f"{status} {days} days ago with no change",
                                   ["mark_no_response", "snooze"]))

        if status == "Saved":
            state = posting_closed(rec, jobs_index, closed_index)
            if state:
                closed_on = parse_day(state["closed_on"])
                if closed_on is None or (today - closed_on).days <= RECENT_CLOSED_DAYS:
                    when = closed_on.isoformat() if closed_on else None
                    msg = (f"You saved this; the posting closed on {when}" if when
                           else "You saved this; the posting closed")
                    items.append(_item("saved_posting_closed", rec, when, msg, ["open", "snooze"]))

    items.sort(key=lambda it: (KIND_ORDER[it["kind"]], it["date"] or "", it["company"].casefold(),
                               it["id"]))
    return items


# ---------------------------------------------------------------- repost hints

_REQ_TOKEN = re.compile(
    r"^(?:(?:req|jr|r|job|id|requisition)?\d{3,}[a-z]?|[a-z]{1,4}\d{4,}[a-z\d]*|\d+[a-z]{0,2}\d+)$")


def normalize_title(title: Any) -> str:
    """Case-folded words without punctuation, accents or req-id-like tokens."""
    s = unicodedata.normalize("NFKD", str(title or ""))
    s = "".join(c for c in s if not unicodedata.combining(c)).casefold()
    words = re.findall(r"[^\W_]+", s)
    keep = [w for w in words if not _REQ_TOKEN.match(w) and w not in ("req", "requisition")]
    return " ".join(keep)


def _same_word(a: str, b: str) -> bool:
    return a == b or (min(len(a), len(b)) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.85)


def title_similarity(a: Any, b: Any) -> float:
    """Dice score over the normalized title words, order-insensitive.

    Words match when equal or nearly equal (typos, plurals). 1.0 means the same
    words; "Process Engineer - Photo" vs "Process Engineer - Etch" is 0.67.
    """
    wa = list(dict.fromkeys(normalize_title(a).split()))
    wb = list(dict.fromkeys(normalize_title(b).split()))
    if not wa or not wb:
        return 0.0
    rest = list(wb)
    matches = 0
    for w in wa:
        for i, v in enumerate(rest):
            if _same_word(w, v):
                matches += 1
                del rest[i]
                break
    return 2 * matches / (len(wa) + len(wb))


def _company_key(name: Any) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", str(name or "")).casefold())


def repost_candidates(record: dict, jobs: dict | Iterable[dict], *,
                      closed_index: dict | None = None, tracked_ids: Iterable[str] = (),
                      threshold: float = REPOST_THRESHOLD) -> list[dict]:
    """Open jobs that may be a repost of this record's closed posting.

    Only for scraped records whose posting is closed. Same company, similar
    normalized title, not already tracked. Returns [{"job", "score"}], best
    first. The caller only shows a hint; linking is the user's choice.
    """
    jobs_index = jobs if isinstance(jobs, dict) else index_jobs({"jobs": list(jobs)})
    if not record.get("job_id") or not posting_closed(record, jobs_index, closed_index):
        return []
    snap = record.get("job_snapshot") or {}
    company = _company_key(snap.get("company"))
    if not company:
        return []
    skip = set(tracked_ids) | {record.get("job_id")}
    skip |= {link.get("from") for link in record.get("job_links") or [] if isinstance(link, dict)}
    out = []
    for job_id, job in jobs_index.items():
        if job_id in skip or _company_key(job.get("company")) != company:
            continue
        score = title_similarity(snap.get("title"), job.get("title"))
        if score >= threshold:
            out.append({"job": job, "score": round(score, 3)})
    out.sort(key=lambda c: (-c["score"], c["job"].get("id", "")))
    return out


# ---------------------------------------------------------------- marks import

class MarksFormatError(ValueError):
    """The marks file is not in the documented format."""


def _mark_value(v: Any) -> tuple[bool, str | None]:
    if isinstance(v, bool):
        return v, None
    if v is None:
        return False, None
    if isinstance(v, str):
        d = parse_day(v)
        if d and re.match(r"^\d{4}-\d{2}-\d{2}", v):
            return True, d.isoformat()
        if v == "":
            return False, None
    raise MarksFormatError(f"mark value must be true/false or a date: {v!r}")


def parse_marks(data: Any) -> dict[str, dict]:
    """Validate an exported marks file. -> {job_id: {"status", "date"}} (marked ones only)."""
    if isinstance(data, (bytes, str)):
        try:
            if isinstance(data, bytes):
                data = data.decode("utf-8-sig")
            data = json.loads(data.lstrip("\ufeff"))
        except ValueError as e:
            raise MarksFormatError(f"not JSON: {e}") from None
    if not isinstance(data, dict) or data.get("version") != MARKS_VERSION:
        raise MarksFormatError("not a semi-jobs marks file (expected version 1)")
    marks = data.get("marks")
    if not isinstance(marks, dict):
        raise MarksFormatError("marks must be an object")
    if len(marks) > MAX_MARKS:
        raise MarksFormatError("too many marks")
    out = {}
    for job_id, m in marks.items():
        if not isinstance(job_id, str) or not job_id.strip() or len(job_id) > 300:
            raise MarksFormatError(f"bad job id {job_id!r}")
        if not isinstance(m, dict):
            raise MarksFormatError(f"mark for {job_id!r} must be an object")
        applied, applied_on = _mark_value(m.get("applied"))
        saved, saved_on = _mark_value(m.get("saved"))
        if applied:
            out[job_id] = {"status": "Applied", "date": applied_on}
        elif saved:
            out[job_id] = {"status": "Saved", "date": saved_on}
    return out


def plan_marks_import(marks_data: Any, records: Iterable[dict], jobs_index: dict | None,
                      closed_index: dict | None = None) -> dict:
    """What "Import marks" would do, without doing it.

    -> {"create": [{"job_id", "status", "date", "job"}],
        "skip":   [{"job_id", "reason", "app_id"}],     already tracked
        "unknown": [job_id, ...]}                       not in jobs.json/closed.json
    Existing records are never changed. Raises MarksFormatError on a bad file.
    """
    marks = parse_marks(marks_data)
    tracked: dict[str, dict] = {}
    for r in records:
        # a record linked to a repost still owns its old job id
        for link in r.get("job_links") or []:
            if isinstance(link, dict) and link.get("from"):
                tracked.setdefault(link["from"], r)
    for r in records:
        if r.get("job_id"):
            tracked[r["job_id"]] = r
    plan: dict[str, list] = {"create": [], "skip": [], "unknown": []}
    for job_id in sorted(marks):
        m = marks[job_id]
        if job_id in tracked:
            rec = tracked[job_id]
            how = "" if rec.get("job_id") == job_id else f", linked to repost {rec.get('job_id')}"
            plan["skip"].append({"job_id": job_id, "app_id": rec["id"],
                                 "reason": f"already tracked ({rec.get('status')}{how})"})
            continue
        job = (jobs_index or {}).get(job_id) or (closed_index or {}).get(job_id)
        if job is None:
            plan["unknown"].append(job_id)
            continue
        plan["create"].append({"job_id": job_id, "status": m["status"], "date": m["date"],
                               "job": job})
    return plan


# ---------------------------------------------------------------- CSV

CSV_COLUMNS = ("id", "job_id", "source", "company", "title", "location", "url", "status",
               "date_applied", "follow_up", "contact", "notes", "cv_files", "cv_sha256",
               "posting_closed_on", "created_at", "updated_at")


_FORMULA_START = "=+-@\uff1d\uff0b\uff0d\uff20"     # ASCII and full-width


def _csv_safe(v: Any) -> str:
    """Text for a cell; one that a spreadsheet could read as a formula (= + - @,
    also full-width or after leading whitespace/newlines) gets a leading '."""
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        v = "; ".join(str(x) for x in v)
    s = str(v)
    stripped = s.lstrip(" \t\r\n\u00a0\u3000")
    if s and (s[0] in "\t\r\n" or (stripped and stripped[0] in _FORMULA_START)):
        s = "'" + s
    return s


def csv_rows(records: Iterable[dict], *, include_jd: bool = False,
             jd_texts: dict[str, str] | None = None) -> list[list[str]]:
    """Header + one row per application (newest applied first).

    include_jd adds a jd_text column from jd_texts {app_id: markdown}.
    """
    header = list(CSV_COLUMNS) + (["jd_text"] if include_jd else [])
    recs = sorted(records, key=lambda r: (r.get("date_applied") or "",
                                          r.get("created_at") or "", r.get("id")), reverse=True)
    rows = [header]
    for r in recs:
        snap = r.get("job_snapshot") or {}
        cvs = [f for f in r.get("files") or [] if f.get("kind") == "cv"]
        vals = {
            **{k: r.get(k) for k in CSV_COLUMNS},
            "company": snap.get("company"), "title": snap.get("title"),
            "location": snap.get("location"), "url": snap.get("url"),
            "cv_files": [f.get("original_name") or f.get("file") for f in cvs],
            "cv_sha256": [f.get("sha256") for f in cvs],
        }
        row = [_csv_safe(vals[c]) for c in CSV_COLUMNS]
        if include_jd:
            row.append(_csv_safe((jd_texts or {}).get(r["id"], "")))
        rows.append(row)
    return rows


def csv_text(rows: list[list[str]]) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\r\n").writerows(rows)
    return buf.getvalue()


# ---------------------------------------------------------------- iCalendar

def ics_escape(text: Any) -> str:
    s = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    s = s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    return "".join(c for c in s if c == "\t" or (ord(c) >= 32 and ord(c) != 127))


def _fold(line: str) -> str:
    """Fold to 75 octets per line (RFC 5545 3.1) without splitting a UTF-8 char."""
    out, cur, size = [], "", 0
    for ch in line:
        n = len(ch.encode("utf-8"))
        limit = 75 if not out else 74          # continuation lines start with a space
        if size + n > limit:
            out.append(cur)
            cur, size = "", 0
        cur += ch
        size += n
    out.append(cur)
    return "\r\n ".join(out)


def _ics_dt(value: str) -> str | None:
    dt = parse_datetime(value)
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return dt.strftime("%Y%m%dT%H%M%S")              # floating local time


def ics_text(records: Iterable[dict], now: datetime | None = None,
             interview_minutes: int = 60) -> str:
    """A VCALENDAR with one event per interview and per follow-up date.

    Interviews: timed events (floating local time unless interview_at has an
    offset). Follow-ups: all-day events, skipped for Rejected/Withdrawn.
    UIDs are stable, so importing again updates instead of duplicating.
    """
    stamp = (now or datetime.now(timezone.utc))
    stamp = stamp.astimezone(timezone.utc) if stamp.tzinfo else stamp
    dtstamp = stamp.strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//apptracker//semi-jobs tracker//EN",
             "CALSCALE:GREGORIAN", "METHOD:PUBLISH"]
    for rec in sorted(records, key=lambda r: r.get("id", "")):
        snap = rec.get("job_snapshot") or {}
        what = " - ".join(x for x in (snap.get("company"), snap.get("title")) if x) or "Application"
        url = snap.get("url") or ""
        for n, iv in enumerate(interview_times(rec), 1):
            start = _ics_dt(iv)
            dt = parse_datetime(iv)
            if not start or dt is None:
                continue
            end_dt = dt + timedelta(minutes=interview_minutes)
            end = (end_dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ") if end_dt.tzinfo
                   else end_dt.strftime("%Y%m%dT%H%M%S"))
            ev = ["BEGIN:VEVENT", f"UID:{rec['id']}-interview-{n}@apptracker",
                  f"DTSTAMP:{dtstamp}", f"DTSTART:{start}", f"DTEND:{end}",
                  f"SUMMARY:{ics_escape('Interview: ' + what)}"]
            if url:
                ev.append(f"DESCRIPTION:{ics_escape(url)}")
            ev.append("END:VEVENT")
            lines += ev
        fu = parse_day(rec.get("follow_up"))
        if fu and rec.get("status") not in CLOSED_STATUSES:
            ev = ["BEGIN:VEVENT", f"UID:{rec['id']}-follow-up@apptracker",
                  f"DTSTAMP:{dtstamp}", f"DTSTART;VALUE=DATE:{fu.strftime('%Y%m%d')}",
                  f"DTEND;VALUE=DATE:{(fu + timedelta(days=1)).strftime('%Y%m%d')}",
                  f"SUMMARY:{ics_escape('Follow up: ' + what)}"]
            if url:
                ev.append(f"DESCRIPTION:{ics_escape(url)}")
            ev.append("END:VEVENT")
            lines += ev
    lines.append("END:VCALENDAR")
    return "".join(_fold(line) + "\r\n" for line in lines)
