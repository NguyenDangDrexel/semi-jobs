"""History: new / closed / reopen, failed-company protection, baseline, retention (spec 8)."""
import json
import os
from datetime import date, datetime, timedelta, timezone

import pytest

from scraper.store import Store, atomic_write_text, sanitize

D0 = date(2026, 12, 1)
NOW = datetime(2026, 12, 1, 11, 0, tzinfo=timezone.utc)


def rec(key, posted=None, label="", type_="Full-time"):
    company = key.split(":")[0]
    return {"id": key, "company": company, "category": "chipmakers", "title": f"Etch {key}",
            "url": f"https://example.com/{key}", "location": "Boise, ID", "state": "ID",
            "location_uncertain": False, "type": type_, "tags": ["A"],
            "posted": posted.isoformat() if posted else None, "posted_label": label}


def matched(*keys, **kw):
    return {k: rec(k, **kw) for k in keys}


def update(store, company, day, keys, listed=None, **kw):
    m = matched(*keys, **kw)
    return store.update_company(company, day, listed if listed is not None else m.keys(), m,
                                now=NOW)


def open_ids(store, day, companies=None):
    return [r["id"] for r in store.open_records(day, companies)]


def test_baseline_run_does_not_mark_everything_new(tmp_path):
    s = Store(tmp_path / "seen.json")
    assert s.is_baseline("Acme")
    stats = update(s, "Acme", D0, ["Acme:1", "Acme:2"])
    assert stats["new"] == 2
    assert not s.is_baseline("Acme")
    recs = s.open_records(D0)
    assert [r["is_new"] for r in recs] == [False, False]
    assert all(r["first_seen"] == "2026-12-01" for r in recs)


def test_baseline_job_with_recent_posted_date_is_new(tmp_path):
    s = Store(tmp_path / "seen.json")
    update(s, "Acme", D0, ["Acme:1"], posted=D0 - timedelta(days=2))
    assert s.open_records(D0)[0]["is_new"] is True


def test_job_found_after_baseline_is_new_by_first_seen(tmp_path):
    s = Store(tmp_path / "seen.json")
    update(s, "Acme", D0, ["Acme:1"])
    d1 = D0 + timedelta(days=1)
    stats = update(s, "Acme", d1, ["Acme:1", "Acme:2"])
    assert stats["new"] == 1
    new = {r["id"]: r["is_new"] for r in s.open_records(d1)}
    assert new == {"Acme:1": False, "Acme:2": True}
    # still new 7 days after first seen, not on day 8
    assert {r["id"]: r["is_new"] for r in s.open_records(d1 + timedelta(days=7))}["Acme:2"]
    assert not {r["id"]: r["is_new"] for r in s.open_records(d1 + timedelta(days=8))}["Acme:2"]


def test_posted_date_decides_when_known(tmp_path):
    s = Store(tmp_path / "seen.json")
    update(s, "Acme", D0, ["Acme:0"])
    d1 = D0 + timedelta(days=1)
    update(s, "Acme", d1, ["Acme:0", "Acme:1"], posted=d1 - timedelta(days=40))
    new = {r["id"]: r["is_new"] for r in s.open_records(d1)}
    assert new["Acme:1"] is False  # first seen today but posted 40 days ago


def test_thirty_plus_label_is_not_new(tmp_path):
    s = Store(tmp_path / "seen.json")
    update(s, "Acme", D0, ["Acme:0"])
    d1 = D0 + timedelta(days=1)
    update(s, "Acme", d1, ["Acme:0", "Acme:1"], label="Posted 30+ Days Ago")
    assert [r["is_new"] for r in s.open_records(d1)] == [False, False]


def test_future_posted_date_is_not_new(tmp_path):
    s = Store(tmp_path / "seen.json")
    update(s, "Acme", D0, ["Acme:1"], posted=D0 + timedelta(days=3))
    assert s.open_records(D0)[0]["is_new"] is False


def test_empty_first_run_is_not_the_baseline(tmp_path):
    s = Store(tmp_path / "seen.json")
    s.update_company("Acme", D0, [], {}, now=NOW)
    assert s.is_baseline("Acme")
    assert s.last_success("Acme") == "2026-12-01T11:00:00Z"
    d1 = D0 + timedelta(days=1)
    update(s, "Acme", d1, ["Acme:1"])          # this is the baseline
    assert s.get("Acme:1")["baseline"] is True
    assert s.open_records(d1)[0]["is_new"] is False


def test_company_counters(tmp_path):
    s = Store(tmp_path / "seen.json")
    update(s, "Acme", D0, ["Acme:1", "Acme:2"])
    assert s.open_count("Acme") == 2 and s.last_fetched("Acme") == 2
    assert s.note_empty_run("Acme") == 1 and s.note_empty_run("Acme") == 2
    update(s, "Acme", D0 + timedelta(days=1), ["Acme:1"])
    assert s.companies["Acme"]["empty_runs"] == 0
    assert s.open_count("Acme") == 1 and s.last_fetched("Acme") == 1


def test_baseline_is_per_company(tmp_path):
    s = Store(tmp_path / "seen.json")
    update(s, "Acme", D0, ["Acme:1"])
    d1 = D0 + timedelta(days=1)
    update(s, "Beta", d1, ["Beta:1"])          # Beta's first run: its baseline
    update(s, "Acme", d1, ["Acme:1", "Acme:2"])
    new = {r["id"]: r["is_new"] for r in s.open_records(d1)}
    assert new == {"Acme:1": False, "Acme:2": True, "Beta:1": False}


def test_missing_job_is_closed_and_reopens(tmp_path):
    s = Store(tmp_path / "seen.json")
    update(s, "Acme", D0, ["Acme:1", "Acme:2"])
    d1 = D0 + timedelta(days=1)
    stats = update(s, "Acme", d1, ["Acme:1"])
    assert stats["closed"] == 1
    assert s.get("Acme:2")["closed_on"] == "2026-12-02"
    assert s.get("Acme:2")["last_seen"] == "2026-12-01"
    assert open_ids(s, d1) == ["Acme:1"]
    assert [r["id"] for r in s.closed_records(d1)] == ["Acme:2"]

    # a second day missing does not move closed_on
    d2 = D0 + timedelta(days=2)
    update(s, "Acme", d2, ["Acme:1"])
    assert s.get("Acme:2")["closed_on"] == "2026-12-02"

    d3 = D0 + timedelta(days=3)
    stats = update(s, "Acme", d3, ["Acme:1", "Acme:2"])
    assert stats["reopened"] == 1 and stats["new"] == 0
    e = s.get("Acme:2")
    assert e["closed_on"] is None and e["last_seen"] == "2026-12-04"
    assert e["first_seen"] == "2026-12-01"
    assert open_ids(s, d3) == ["Acme:1", "Acme:2"]
    assert s.closed_records(d3) == []


def test_failed_company_is_untouched(tmp_path):
    """A failed company is never passed to update_company; updating another
    company must not close or change its postings."""
    s = Store(tmp_path / "seen.json")
    update(s, "Acme", D0, ["Acme:1"])
    update(s, "Beta", D0, ["Beta:1"])
    before = json.loads(json.dumps(s.jobs["Beta:1"]))
    d1 = D0 + timedelta(days=1)
    update(s, "Acme", d1, [])   # Acme succeeded with nothing; Beta failed (no call)
    assert s.get("Acme:1")["closed_on"] == "2026-12-02"
    assert s.jobs["Beta:1"] == before
    assert open_ids(s, d1) == ["Beta:1"]


def test_listed_but_no_longer_matching_is_removed_not_closed(tmp_path):
    s = Store(tmp_path / "seen.json")
    update(s, "Acme", D0, ["Acme:1", "Acme:2"])
    d1 = D0 + timedelta(days=1)
    stats = update(s, "Acme", d1, ["Acme:1"], listed=["Acme:1", "Acme:2"])
    assert stats == {"new": 0, "closed": 0, "reopened": 0, "removed": 1, "open": 1}
    assert s.get("Acme:2") is None
    assert s.closed_records(d1) == []


def test_details_of_non_matching_job_are_kept(tmp_path):
    """Details fetched for a posting that then did not match are cached in a
    small entry (no record), so they are not fetched again."""
    s = Store(tmp_path / "seen.json")
    m = matched("Acme:1")
    s.update_company("Acme", D0, ["Acme:1", "Acme:2"], m,
                     details={"Acme:1": {"a": 1}, "Acme:2": {"country": "Taiwan"}})
    assert s.get_details("Acme:2") == {"country": "Taiwan"}
    assert "record" not in s.get("Acme:2")
    assert open_ids(s, D0) == ["Acme:1"]
    # still listed, still not matching: kept, not closed, not on the site
    d1 = D0 + timedelta(days=1)
    stats = s.update_company("Acme", d1, ["Acme:1", "Acme:2"], m)
    assert stats["new"] == 0 and stats["closed"] == 0
    assert s.get("Acme:2")["last_seen"] == "2026-12-02"
    # gone from the source: closed quietly (never in closed.json), pruned later
    d2 = D0 + timedelta(days=2)
    stats = s.update_company("Acme", d2, ["Acme:1"], m)
    assert stats["closed"] == 0 and s.get("Acme:2")["closed_on"] == "2026-12-03"
    assert s.closed_records(d2) == []
    assert s.prune(d2 + timedelta(days=181)) == 1 and s.get("Acme:2") is None


def test_stub_that_starts_matching_keeps_first_seen(tmp_path):
    s = Store(tmp_path / "seen.json")
    s.update_company("Acme", D0, ["Acme:1"], {}, details={"Acme:1": {"x": 1}})
    d1 = D0 + timedelta(days=1)
    stats = update(s, "Acme", d1, ["Acme:1"])
    assert stats["new"] == 1
    rec = s.open_records(d1)[0]
    assert rec["first_seen"] == "2026-12-01"
    assert s.get_details("Acme:1") == {"x": 1}


def test_unmatched_job_with_details_loses_only_its_record(tmp_path):
    s = Store(tmp_path / "seen.json")
    m = matched("Acme:1")
    s.update_company("Acme", D0, m.keys(), m, details={"Acme:1": {"x": 1}})
    stats = s.update_company("Acme", D0 + timedelta(days=1), ["Acme:1"], {})
    assert stats["removed"] == 1
    assert s.get_details("Acme:1") == {"x": 1} and "record" not in s.get("Acme:1")
    assert open_ids(s, D0) == [] and s.closed_records(D0) == []


def test_details_are_cached(tmp_path):
    s = Store(tmp_path / "seen.json")
    m = matched("Acme:1")
    s.update_company("Acme", D0, m.keys(), m, details={"Acme:1": {"startDate": "2026-11-30"}})
    assert s.get_details("Acme:1") == {"startDate": "2026-11-30"}
    assert s.get_details("Acme:9") is None
    # a later run without new details keeps the cache
    s.update_company("Acme", D0 + timedelta(days=1), m.keys(), m)
    assert s.get_details("Acme:1") == {"startDate": "2026-11-30"}


def test_record_is_refreshed(tmp_path):
    s = Store(tmp_path / "seen.json")
    update(s, "Acme", D0, ["Acme:1"])
    m = matched("Acme:1")
    m["Acme:1"]["title"] = "Renamed"
    s.update_company("Acme", D0 + timedelta(days=1), m.keys(), m)
    assert s.open_records(D0)[0]["title"] == "Renamed"


def test_retention(tmp_path):
    s = Store(tmp_path / "seen.json")
    update(s, "Acme", D0, ["Acme:1", "Acme:2", "Acme:3"])
    update(s, "Acme", D0 + timedelta(days=1), ["Acme:2", "Acme:3"])   # 1 closed on D0+1
    day = D0 + timedelta(days=1 + 30)
    update(s, "Acme", day, ["Acme:2", "Acme:3"])
    assert [r["id"] for r in s.closed_records(day)] == ["Acme:1"]      # 30 days: listed
    day31 = day + timedelta(days=1)
    update(s, "Acme", day31, ["Acme:2", "Acme:3"])
    assert [r["id"] for r in s.closed_records(day31)] == []            # 31 days: gone
    assert s.get("Acme:1") is not None                                 # but still in state

    update(s, "Acme", D0 + timedelta(days=100), ["Acme:3"])           # 2 closed on D0+100

    assert s.prune(D0 + timedelta(days=1 + 180)) == 0       # exactly 180 days: kept
    assert s.prune(D0 + timedelta(days=1 + 181)) == 1       # 181 days: pruned
    assert s.get("Acme:1") is None and s.get("Acme:2") is not None
    assert s.get("Acme:3")["closed_on"] is None


def test_closed_records_order_and_fields(tmp_path):
    s = Store(tmp_path / "seen.json")
    update(s, "Acme", D0, ["Acme:1", "Acme:2", "Acme:3"])
    update(s, "Acme", D0 + timedelta(days=1), ["Acme:2", "Acme:3"])
    update(s, "Acme", D0 + timedelta(days=2), ["Acme:3"])
    closed = s.closed_records(D0 + timedelta(days=2))
    assert [r["id"] for r in closed] == ["Acme:2", "Acme:1"]
    assert closed[0]["closed_on"] == "2026-12-03" and closed[0]["last_seen"] == "2026-12-02"
    assert closed[0]["is_new"] is False


def test_company_filter(tmp_path):
    s = Store(tmp_path / "seen.json")
    update(s, "Acme", D0, ["Acme:1"])
    update(s, "Beta", D0, ["Beta:1"])
    assert open_ids(s, D0, {"Beta"}) == ["Beta:1"]


def test_save_and_load_round_trip(tmp_path):
    path = tmp_path / "state" / "seen.json"
    s = Store(path)
    update(s, "Acme", D0, ["Acme:2", "Acme:1"])
    s.save()
    text = path.read_text(encoding="utf-8")
    assert "\r" not in text
    lines = text.splitlines()
    assert lines[0] == "{"
    assert [ln.split('"')[1] for ln in lines if ln.startswith('"Acme:')] == ["Acme:1", "Acme:2"]
    s2 = Store.load(path)
    assert s2.jobs == s.jobs and s2.companies == s.companies
    assert s2.companies["Acme"] == {"baseline_on": "2026-12-01", "empty_runs": 0,
                                    "last_fetched": 2,
                                    "last_success": "2026-12-01T11:00:00Z"}
    # stable output: saving again gives the same bytes
    s2.save()
    assert path.read_text(encoding="utf-8") == text
    assert not list(path.parent.glob("*.tmp"))


def test_load_missing_and_empty(tmp_path):
    assert Store.load(tmp_path / "nope.json").jobs == {}
    p = tmp_path / "empty.json"
    p.write_text("", encoding="utf-8")
    assert Store.load(p).jobs == {}


def test_load_corrupt_raises(tmp_path):
    p = tmp_path / "seen.json"
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="not valid JSON"):
        Store.load(p)


def test_atomic_write_replaces(tmp_path):
    p = tmp_path / "a" / "x.json"
    atomic_write_text(p, "one")
    atomic_write_text(p, "two\n")
    assert p.read_bytes() == b"two\n"
    assert [f.name for f in p.parent.iterdir()] == ["x.json"]
    if os.name == "posix":  # world-readable for GitHub Pages (mkstemp makes 0600)
        assert p.stat().st_mode & 0o777 == 0o644


def test_atomic_write_survives_lone_surrogate(tmp_path):
    p = tmp_path / "x.txt"
    atomic_write_text(p, "bad \ud83d title")
    assert p.read_bytes() == b"bad ? title"


def test_sanitize():
    assert sanitize({"t": "a\ud83db", "l": ["\udc00", 1], "n": None}) == \
        {"t": "a\ufffdb", "l": ["\ufffd", 1], "n": None}
    assert sanitize("ok \U0001F600") == "ok \U0001F600"
