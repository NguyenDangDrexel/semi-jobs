"""apptracker.attention: Needs attention, posting closed, repost hints, marks
import, CSV and .ics (TRACKER_SPEC 4, 5.3, 12)."""
from __future__ import annotations

import csv
import io
import json
import re
from datetime import date, datetime, timedelta, timezone

import pytest

from apptracker import attention as at
from apptracker.storage import Store

TODAY = date(2026, 12, 22)


def rec(id_="a1", *, status="Applied", history=None, job_id="Micron:JR1", company="Micron",
        title="Process Engineer - Photo", **extra):
    history = history if history is not None else [{"status": status, "at": "2026-12-01T09:00:00",
                                                     "note": ""}]
    r = {"id": id_, "job_id": job_id, "source": "scraped" if job_id else "manual",
         "job_snapshot": {"company": company, "title": title, "url": "https://example.com/j/1"},
         "status": status, "status_history": history, "date_applied": "2026-12-01",
         "follow_up": None, "snooze_until": None, "posting_closed_on": None, "files": [],
         "contact": "", "notes": "", "created_at": "2026-12-01T09:00:00",
         "updated_at": "2026-12-01T09:00:00", "job_links": []}
    r.update(extra)
    return r


def job(id_, company="Micron", title="Process Engineer - Photo", **extra):
    return {"id": id_, "company": company, "title": title, **extra}


def jobs_index(*jobs):
    return {j["id"]: j for j in jobs}


OPEN = jobs_index(job("Micron:JR1"), job("Other:1", company="Other", title="Anything"))


def kinds(items):
    return [(i["kind"], i["id"]) for i in items]


# ---------------------------------------------------------------- jobs files

def test_index_jobs_checks_shape(tmp_path):
    assert at.index_jobs({"jobs": [job("a:1"), {"no": "id"}, "junk"]}) == {"a:1": job("a:1")}
    for bad in ({}, {"jobs": {}}, [], None):
        with pytest.raises(ValueError):
            at.index_jobs(bad)
    p = tmp_path / "jobs.json"
    p.write_text(json.dumps({"generated_at": "x", "jobs": [job("a:1")]}), encoding="utf-8")
    assert list(at.read_jobs_file(p)) == ["a:1"]


# ---------------------------------------------------------------- posting closed

def test_posting_closed_states():
    r = rec()
    assert at.posting_closed(r, OPEN, {}) is None
    gone = jobs_index(job("Other:1"))
    assert at.posting_closed(r, gone, {}) == {"closed_on": None}
    closed = {"Micron:JR1": job("Micron:JR1", closed_on="2026-12-20")}
    assert at.posting_closed(r, gone, closed) == {"closed_on": "2026-12-20"}
    # an empty/missing jobs list proves nothing
    assert at.posting_closed(r, {}, {}) is None
    assert at.posting_closed(r, None, None) is None
    assert at.posting_closed(r, None, closed) == {"closed_on": "2026-12-20"}
    # manual records are never closed
    assert at.posting_closed(rec(job_id=None), gone, closed) is None
    # stored date is used when closed.json no longer lists it (older than 30 days)
    assert at.posting_closed(rec(posting_closed_on="2026-10-01"), gone, {}) == \
        {"closed_on": "2026-10-01"}


def test_posting_closed_updates():
    gone = jobs_index(job("Other:1"))
    closed = {"Micron:JR1": job("Micron:JR1", closed_on="2026-12-20")}
    recs = [rec("a"), rec("b", job_id="Micron:JR9"), rec("c", job_id="Other:1",
                                                         posting_closed_on="2026-12-01"),
            rec("d", job_id=None), rec("e", job_id="Micron:JR8", posting_closed_on="2026-12-02")]
    assert at.posting_closed_updates(recs, gone, closed, TODAY) == [
        ("a", "2026-12-20"), ("b", "2026-12-22"), ("c", None)]
    assert at.posting_closed_updates(recs, {}, {}, TODAY) == []


def test_record_for_vanished_job_keeps_files(tmp_path):
    store = Store(tmp_path / "data", clock=lambda: datetime(2026, 12, 20, 9, 0))
    r = store.create_from_job(job("Micron:JR1"), status="Applied")
    store.add_file(r["id"], b"%PDF-1.4\n%%EOF\n", "cv.pdf")
    store.save_jd(r["id"], "JD text")
    today_jobs = jobs_index(job("Other:1"))          # Micron:JR1 disappeared
    r = store.load(r["id"])
    state = at.posting_closed(r, today_jobs, {})
    assert state is not None
    (app_id, closed_on), = at.posting_closed_updates([r], today_jobs, {}, TODAY)
    r = store.update(app_id, posting_closed_on=closed_on)
    assert r["posting_closed_on"] == "2026-12-22"
    assert [f["file"] for f in r["files"]] == ["cv - cv.pdf"]
    assert store.read_jd(r["id"]) == "JD text"


# ---------------------------------------------------------------- needs attention

def test_follow_up_due():
    recs = [rec("due", follow_up="2026-12-22"), rec("past", follow_up="2026-12-10"),
            rec("future", follow_up="2026-12-23"),
            rec("rejected", status="Rejected", follow_up="2026-12-10")]
    items = [i for i in at.needs_attention(recs, TODAY, OPEN) if i["kind"] == "follow_up_due"]
    assert [i["id"] for i in items] == ["past", "due"]
    assert items[1]["message"] == "Follow up today"
    assert items[0]["message"] == "Follow-up was due 2026-12-10"


def test_stale_applied_and_assessment():
    h = lambda st, at_: [{"status": st, "at": at_, "note": ""}]
    recs = [
        rec("old", history=h("Applied", "2026-12-01T10:00:00")),            # 21 days
        rec("young", history=h("Applied", "2026-12-02T10:00:00")),          # 20 days
        rec("assess", status="Assessment", history=h("Assessment", "2026-11-01T10:00:00")),
        rec("iv", status="Interview", history=h("Interview", "2026-11-01T10:00:00")),
        rec("nohist", history=[], date_applied="2026-11-20"),
    ]
    items = at.needs_attention(recs, TODAY, OPEN, stale_days=21)
    stale = [i for i in items if i["kind"] == "stale"]
    assert [i["id"] for i in stale] == ["assess", "nohist", "old"]
    assert stale[2]["actions"] == ["mark_no_response", "snooze"]
    assert stale[2]["message"] == "Applied 21 days ago with no change"
    assert [i["id"] for i in at.needs_attention(recs, TODAY, OPEN, stale_days=60)
            if i["kind"] == "stale"] == []


def test_snooze_hides_for_seven_days(tmp_path):
    store = Store(tmp_path / "data", clock=lambda: datetime(2026, 11, 1, 9, 0))
    r = store.create_from_job(job("Micron:JR1"), status="Applied")
    r = store.update(r["id"], follow_up="2026-12-01")
    assert {i["kind"] for i in at.needs_attention([r], TODAY, OPEN)} == {"stale", "follow_up_due"}
    r = store.snooze(r["id"], 7, today=TODAY)
    for d in range(7):
        assert at.needs_attention([r], TODAY + timedelta(days=d), OPEN) == [], d
    assert {i["kind"] for i in at.needs_attention([r], TODAY + timedelta(days=7), OPEN)} == \
        {"stale", "follow_up_due"}


def test_mark_no_response_clears_stale(tmp_path):
    store = Store(tmp_path / "data", clock=lambda: datetime(2026, 11, 1, 9, 0))
    r = store.create_from_job(job("Micron:JR1"), status="Applied")
    assert kinds(at.needs_attention([r], TODAY, OPEN)) == [("stale", r["id"])]
    r = store.set_status(r["id"], "No response", at=datetime(2026, 12, 22, 8, 0))
    assert at.needs_attention([r], TODAY, OPEN) == []


def test_interview_soon():
    def iv(id_, when, status="Interview"):
        hist = [{"status": "Applied", "at": "2026-12-01T09:00:00", "note": ""},
                {"status": "Interview", "at": "2026-12-15T09:00:00", "note": "",
                 "interview_at": when}]
        if status != "Interview":
            hist.append({"status": status, "at": "2026-12-20T09:00:00", "note": ""})
        return rec(id_, status=status, history=hist)
    recs = [iv("today", "2026-12-22T15:00"), iv("in7", "2026-12-29T09:30"),
            iv("in8", "2026-12-30T09:30"), iv("past", "2026-12-21T09:00"),
            iv("withdrawn", "2026-12-23T10:00", status="Withdrawn"),
            iv("snoozed", "2026-12-23T10:00")]
    recs[-1]["snooze_until"] = "2026-12-29"
    items = at.needs_attention(recs, TODAY, OPEN)
    assert [(i["id"], i["date"]) for i in items if i["kind"] == "interview_soon"] == [
        ("today", "2026-12-22T15:00"), ("snoozed", "2026-12-23T10:00"), ("in7", "2026-12-29T09:30")]
    assert items[0]["message"] == "Interview on 2026-12-22 15:00"
    assert items[0]["kind"] == "interview_soon"           # most urgent first


def test_saved_posting_closed():
    gone = jobs_index(job("Other:1"))
    closed = {"Micron:JR1": job("Micron:JR1", closed_on="2026-12-20"),
              "Micron:OLD": job("Micron:OLD", closed_on="2026-11-01")}
    recs = [rec("saved", status="Saved"),
            rec("old", status="Saved", job_id="Micron:OLD"),
            rec("applied", status="Applied", history=[{"status": "Applied",
                                                       "at": "2026-12-20T09:00:00"}]),
            rec("manual", status="Saved", job_id=None)]
    items = at.needs_attention(recs, TODAY, gone, closed)
    assert kinds(items) == [("saved_posting_closed", "saved")]
    assert items[0]["message"] == "You saved this; the posting closed on 2026-12-20"
    # jobs.json failed to load: nothing is claimed closed
    assert at.needs_attention(recs, TODAY, {}, {}) == []


def test_needs_attention_order_and_shape():
    recs = [rec("stale1", history=[{"status": "Applied", "at": "2026-11-01T09:00:00"}],
                follow_up="2026-12-01")]
    items = at.needs_attention(recs, TODAY, OPEN)
    assert [i["kind"] for i in items] == ["follow_up_due", "stale"]
    assert set(items[0]) == {"kind", "id", "job_id", "company", "title", "status", "date",
                             "message", "actions"}


# ---------------------------------------------------------------- repost

@pytest.mark.parametrize("a,b,similar", [
    ("Process Engineer - Photo", "Process Engineer - Photo", True),
    ("Process Engineer - Photo (R12345)", "Process Engineer, Photo - JR99881", True),
    ("Process Engineer - Photo", "PHOTO Process Engineer", True),
    ("Sr. Packaging Engineer #2026-10432", "Sr Packaging Engineer", True),
    ("Process Engineer - Photo", "Process Engineers - Photo", True),
    ("Thermal Engineer - REQ123456", "Thermal Engineer", True),
    ("Process Engineer - Photo", "Process Engineer - Etch", False),
    ("Process Engineer", "Thermal Engineer", False),
    ("Senior Process Engineer", "Process Engineer", False),
    ("Semiconductor Process Engineer Photo Lithography",
     "Semiconductor Process Engineer Etch Lithography", False),
    ("", "Process Engineer", False),
])
def test_title_similarity(a, b, similar):
    assert (at.title_similarity(a, b) >= at.REPOST_THRESHOLD) is similar


def test_normalize_title_drops_req_ids_keeps_meaning():
    assert at.normalize_title("Process Engineer – Photo (JR108640)") == "process engineer photo"
    assert at.normalize_title("Ingénieur R&D 3D/28nm, Req# 2026-12345") == "ingenieur r d 3d 28nm"


def test_repost_hint():
    r = rec(status="Applied")
    jobs = [job("Micron:JR2", title="Process Engineer, Photo (JR20002)"),
            job("Micron:JR3", title="Process Engineer - Etch"),
            job("Intel:9", company="Intel", title="Process Engineer - Photo"),
            job("Micron:JR4", company="MICRON", title="Photo Process Engineer")]
    hints = at.repost_candidates(r, jobs)
    assert [h["job"]["id"] for h in hints] == ["Micron:JR2", "Micron:JR4"]
    assert hints[0]["score"] == 1.0
    # still open -> no hint
    assert at.repost_candidates(r, jobs + [job("Micron:JR1")]) == []
    # already tracked elsewhere -> not suggested
    assert [h["job"]["id"] for h in at.repost_candidates(r, jobs, tracked_ids={"Micron:JR2"})] \
        == ["Micron:JR4"]
    # different titles only -> no hint
    assert at.repost_candidates(r, [job("Micron:JR3", title="Thermal Engineer")]) == []
    # manual records get none
    assert at.repost_candidates(rec(job_id=None), jobs) == []


def test_linking_a_repost_keeps_history(tmp_path):
    store = Store(tmp_path / "data", clock=lambda: datetime(2026, 12, 20, 9, 0))
    r = store.create_from_job(job("Micron:JR1"), status="Applied")
    r = store.set_status(r["id"], "Interview", interview_at="2027-01-05T10:00")
    hint = at.repost_candidates(r, [job("Micron:JR2", title="Process Engineer, Photo")])[0]
    linked = store.link_job(r["id"], hint["job"])
    assert linked["job_id"] == "Micron:JR2"
    assert linked["status_history"] == r["status_history"]
    assert linked["job_links"][0]["from"] == "Micron:JR1"
    # now open again: no more hint; and the old id is never suggested back
    assert at.repost_candidates(linked, [job("Micron:JR2"), job("Micron:JR1")]) == []


# ---------------------------------------------------------------- marks import

def test_marks_import_plan():
    marks = {"version": 1, "exported_at": "2026-12-22T10:00:00Z", "marks": {
        "Micron:JR1": {"saved": True, "applied": True},
        "Micron:JR2": {"saved": True, "applied": False},
        "Micron:JR3": {"saved": False, "applied": "2026-12-18"},
        "Micron:GONE": {"saved": True},
        "Micron:CLOSED": {"saved": "2026-12-01", "applied": False},
        "Micron:NONE": {"saved": False, "applied": False},
        "Micron:TRACKED": {"applied": True},
    }}
    jobs = jobs_index(job("Micron:JR1"), job("Micron:JR2"), job("Micron:JR3"),
                      job("Micron:TRACKED"))
    closed = {"Micron:CLOSED": job("Micron:CLOSED", closed_on="2026-12-10")}
    existing = [rec("x", job_id="Micron:TRACKED", status="Saved")]
    plan = at.plan_marks_import(json.dumps(marks), existing, jobs, closed)
    assert [(c["job_id"], c["status"], c["date"]) for c in plan["create"]] == [
        ("Micron:CLOSED", "Saved", "2026-12-01"), ("Micron:JR1", "Applied", None),
        ("Micron:JR2", "Saved", None), ("Micron:JR3", "Applied", "2026-12-18")]
    assert plan["create"][1]["job"] == jobs["Micron:JR1"]
    assert plan["skip"] == [{"job_id": "Micron:TRACKED", "app_id": "x",
                             "reason": "already tracked (Saved)"}]
    assert plan["unknown"] == ["Micron:GONE"]


def test_marks_import_creates_without_duplicates(tmp_path):
    store = Store(tmp_path / "data", clock=lambda: datetime(2026, 12, 22, 9, 0))
    jobs = jobs_index(job("Micron:JR1"), job("Micron:JR2"))
    marks = {"version": 1, "marks": {"Micron:JR1": {"saved": True, "applied": False},
                                     "Micron:JR2": {"saved": False, "applied": "2026-12-18"},
                                     "Nope:1": {"saved": True}}}

    def run():
        plan = at.plan_marks_import(marks, store.list_all(), jobs)
        for c in plan["create"]:
            on = date.fromisoformat(c["date"]) if c["date"] else None
            store.create_from_job(c["job"], status=c["status"], on=on,
                                  note="imported from site marks")
        return plan
    first = run()
    assert len(first["create"]) == 2 and first["unknown"] == ["Nope:1"]
    second = run()
    assert second["create"] == [] and len(second["skip"]) == 2
    recs = {r["job_id"]: r for r in store.list_all()}
    assert len(recs) == 2
    assert recs["Micron:JR2"]["status"] == "Applied"
    assert recs["Micron:JR2"]["date_applied"] == "2026-12-18"
    assert recs["Micron:JR1"]["status"] == "Saved"


@pytest.mark.parametrize("bad", [
    "not json", "[]", {"marks": {}}, {"version": 2, "marks": {}}, {"version": 1},
    {"version": 1, "marks": []}, {"version": 1, "marks": {"a:1": True}},
    {"version": 1, "marks": {"a:1": {"saved": "yes"}}},
    {"version": 1, "marks": {"": {"saved": True}}},
    {"version": 1, "marks": {"a:1": {"saved": 1}}},
])
def test_marks_bad_files_raise_clean_error(bad):
    with pytest.raises(at.MarksFormatError):
        at.plan_marks_import(bad, [], OPEN)


def test_marks_unknown_ids_reported_even_without_jobs():
    plan = at.plan_marks_import({"version": 1, "marks": {"x:1": {"saved": True}}}, [], None)
    assert plan == {"create": [], "skip": [], "unknown": ["x:1"]}


# ---------------------------------------------------------------- CSV

def test_csv_rows_and_formula_injection():
    r1 = rec("a", notes="=HYPERLINK(\"http://evil\")", contact="+1 555",
             files=[{"kind": "cv", "file": "cv - CV v3.pdf", "original_name": "CV v3.pdf",
                     "sha256": "ab" * 32},
                    {"kind": "other", "file": "file - x.txt", "original_name": "x.txt"}])
    r2 = rec("b", date_applied="2026-12-10", title="Kỹ sư, \"quoted\"\nline")
    rows = at.csv_rows([r1, r2], include_jd=True, jd_texts={"a": "-JD text", "b": "plain"})
    assert rows[0] == list(at.CSV_COLUMNS) + ["jd_text"]
    assert [r[0] for r in rows[1:]] == ["b", "a"]            # newest applied first
    by_id = {r[0]: dict(zip(rows[0], r)) for r in rows[1:]}
    assert by_id["a"]["notes"].startswith("'=")
    assert by_id["a"]["contact"] == "'+1 555"
    assert by_id["a"]["jd_text"] == "'-JD text"
    assert by_id["a"]["cv_files"] == "CV v3.pdf"
    assert by_id["a"]["cv_sha256"] == "ab" * 32
    text = at.csv_text(rows)
    assert "\r\n" in text
    parsed = list(csv.reader(io.StringIO(text)))
    assert parsed[1][4] == "Kỹ sư, \"quoted\"\nline"
    assert "jd_text" not in at.csv_rows([r1])[0]


# ---------------------------------------------------------------- iCalendar

def unfold(text):
    return text.replace("\r\n ", "")


def test_ics_text():
    hist = [{"status": "Applied", "at": "2026-12-01T09:00:00"},
            {"status": "Interview", "at": "2026-12-15T09:00:00", "interview_at": "2027-01-05T14:00"},
            {"status": "Interview", "at": "2026-12-16T09:00:00",
             "interview_at": "2027-01-12T10:00:00-05:00"}]
    recs = [rec("a", status="Interview", history=hist, follow_up="2027-01-08",
                company="Micron; Inc, \\ 🚀", title="Engineer\nPhoto " + "x" * 120),
            rec("b", status="Rejected", follow_up="2027-01-08")]
    now = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc)
    text = at.ics_text(recs, now=now)
    assert text.startswith("BEGIN:VCALENDAR\r\nVERSION:2.0\r\n")
    assert text.endswith("END:VCALENDAR\r\n")
    assert "\n" not in text.replace("\r\n", "")              # CRLF only
    for line in text.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75
    flat = unfold(text)
    assert flat.count("BEGIN:VEVENT") == 3 and flat.count("END:VEVENT") == 3
    assert "DTSTART:20270105T140000\r\nDTEND:20270105T150000" in flat
    assert "DTSTART:20270112T150000Z\r\nDTEND:20270112T160000Z" in flat
    assert "DTSTART;VALUE=DATE:20270108\r\nDTEND;VALUE=DATE:20270109" in flat
    assert "UID:a-interview-1@apptracker" in flat and "UID:a-follow-up@apptracker" in flat
    assert "UID:b-" not in flat                               # rejected: no reminder
    assert "DTSTAMP:20261222T150000Z" in flat
    assert "SUMMARY:Interview: Micron\\; Inc\\, \\\\ 🚀 - Engineer\\nPhoto" in flat
    assert re.search(r"^PRODID:", flat, re.M)


def test_ics_escape_and_empty():
    assert at.ics_escape("a,b;c\\d\r\ne\x00") == "a\\,b\\;c\\\\d\\ne"
    text = at.ics_text([], now=datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc))
    assert "BEGIN:VEVENT" not in text and text.count("\r\n") == 6


# ---------------------------------------------------------------- review fixes (T1)

def test_marks_import_skips_job_ids_linked_to_a_repost(tmp_path):
    store = Store(tmp_path / "data", clock=lambda: datetime(2026, 12, 20, 9, 0))
    r = store.create_from_job(job("Micron:JR1"), status="Applied")
    store.link_job(r["id"], job("Micron:JR2"))
    jobs = jobs_index(job("Micron:JR2"))
    closed = {"Micron:JR1": job("Micron:JR1", closed_on="2026-12-20")}
    marks = {"version": 1, "marks": {"Micron:JR1": {"applied": "2026-12-10"},
                                     "Micron:JR2": {"saved": True}}}
    plan = at.plan_marks_import(marks, store.list_all(), jobs, closed)
    assert plan["create"] == [] and plan["unknown"] == []
    assert [(s["job_id"], s["app_id"]) for s in plan["skip"]] == [
        ("Micron:JR1", r["id"]), ("Micron:JR2", r["id"])]
    assert plan["skip"][0]["reason"] == "already tracked (Applied, linked to repost Micron:JR2)"


def test_bom_in_jobs_and_marks_files(tmp_path):
    p = tmp_path / "jobs.json"
    p.write_text(json.dumps({"jobs": [job("a:1")]}), encoding="utf-8-sig")
    assert list(at.read_jobs_file(p)) == ["a:1"]
    raw = json.dumps({"version": 1, "marks": {"a:1": {"saved": True}}})
    for data in (raw.encode("utf-8-sig"), "\ufeff" + raw):
        assert at.parse_marks(data) == {"a:1": {"status": "Saved", "date": None}}


@pytest.mark.parametrize("value,expected", [
    (" =1+1", "' =1+1"),
    ("\n=1+1", "'\n=1+1"),
    ("\t1", "'\t1"),
    ("\uff1d1+1", "'\uff1d1+1"),
    ("\u3000@SUM(A1)", "'\u3000@SUM(A1)"),
    ("-2", "'-2"),
    ("plain text", "plain text"),
    ("a=b", "a=b"),
    ("", ""),
])
def test_csv_formula_guard(value, expected):
    assert at._csv_safe(value) == expected


def test_ics_drops_delete_char():
    assert at.ics_escape("a\x7fb") == "ab"
