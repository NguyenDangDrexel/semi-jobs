"""apptracker.index: SQLite FTS5 search (with LIKE fallback), sync and rebuild."""
from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import datetime

import pytest

from apptracker import index as ix
from apptracker.index import Index
from apptracker.storage import Store

JD_MICRON = """# Process Engineer - Photo

You will own **photolithography** process control on 300 mm wafers.
Experience with SEM, FIB and design of experiments. Kỹ sư welcome.
"""
JD_AMAT = """# Thermal Engineer

Run Ansys Fluent and COMSOL simulations for chamber heat transfer.
<script>alert('x')</script>
"""


def clock():
    return datetime(2026, 12, 22, 12, 0, 0)


@pytest.fixture(params=["fts5", "like"])
def mode(request):
    if request.param == "fts5" and not ix.fts5_available():
        pytest.skip("SQLite build has no FTS5")
    return request.param


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "Docs ệ 文件" / "JobApplications", clock=clock)
    a = s.create_from_job({"id": "Micron:JR1", "company": "Micron",
                           "title": "Process Engineer - Photo"}, status="Applied")
    s.save_jd(a["id"], JD_MICRON)
    s.update(a["id"], notes="Recruiter said team is growing", contact="Ann Nguyễn")
    b = s.create_from_job({"id": "Applied Materials:R2", "company": "Applied Materials",
                           "title": "Thermal Engineer"})
    s.save_jd(b["id"], JD_AMAT)
    s.create_manual(company="Tiny Fab", title="Etch Technician")
    return s


def make_index(tmp_path, mode, name="index.sqlite3", **kw):
    return Index(tmp_path / "app dir ệ" / name, use_fts=(mode == "fts5"), **kw)


def ids_for(store, company):
    return [r["id"] for r in store.list_all() if r["job_snapshot"]["company"] == company]


def test_sync_and_search_fields(tmp_path, store, mode):
    idx = make_index(tmp_path, mode)
    assert idx.fts == (mode == "fts5")
    counts = idx.sync(store)
    assert counts == {"added": 3, "updated": 0, "removed": 0, "unchanged": 0, "errors": 0}
    micron = ids_for(store, "Micron")
    assert [r["id"] for r in idx.search("photolithography")] == micron
    assert [r["id"] for r in idx.search("recruiter growing")] == micron      # notes, AND
    assert [r["id"] for r in idx.search("nguyễn")] == micron                 # contact
    assert [r["id"] for r in idx.search("COMSOL")] == ids_for(store, "Applied Materials")
    assert [r["id"] for r in idx.search("tiny")] == ids_for(store, "Tiny Fab")
    assert idx.search("photolithography COMSOL") == []
    assert idx.search("") == [] and idx.search("  !!! ") == []
    assert {r["id"] for r in idx.search("engineer")} == set(micron + ids_for(store, "Applied Materials"))
    assert idx.count() == 3


def test_prefix_and_snippet_highlight(tmp_path, store, mode):
    idx = make_index(tmp_path, mode)
    idx.sync(store)
    res = idx.search("photolith")
    assert len(res) == 1 and "jd" in res[0]["fields"]
    jd = next(s for s in res[0]["snippets"] if s["field"] == "jd")
    marked = [p["text"] for p in jd["parts"] if p["match"]]
    assert marked and all(m.lower().startswith("photolith") for m in marked)
    assert "process control" in "".join(p["text"] for p in jd["parts"])


def test_snippets_are_plain_text_and_html_helper_escapes(tmp_path, store, mode):
    idx = make_index(tmp_path, mode)
    idx.sync(store)
    res = idx.search("alert")
    assert len(res) == 1
    parts = next(s for s in res[0]["snippets"] if s["field"] == "jd")["parts"]
    html_out = ix.snippet_html(parts)
    assert "<script>" not in html_out and "&lt;script&gt;" in html_out
    assert "<mark>alert</mark>" in html_out


@pytest.mark.parametrize("q", ['"', "AND", "OR NOT", "*", "photo*", "(x", "col:val", "{a b}: c",
                               "NEAR(a b)", "a' OR 1=1 --", "%", "_", "\\"])
def test_hostile_queries_do_not_crash(tmp_path, store, mode, q):
    idx = make_index(tmp_path, mode)
    idx.sync(store)
    assert isinstance(idx.search(q), list)


def test_external_edit_and_delete_picked_up(tmp_path, store, mode):
    idx = make_index(tmp_path, mode)
    idx.sync(store)
    micron = ids_for(store, "Micron")[0]
    folder = store.folder_of(micron)
    path = folder / "application.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["notes"] = "Edited outside: zebrafish"
    path.write_text(json.dumps(data), encoding="utf-8")
    (folder / "job_description.md").write_text("Totally new JD about cryogenics.", encoding="utf-8")
    counts = idx.sync(store)
    assert counts["updated"] == 1 and counts["unchanged"] == 2
    assert [r["id"] for r in idx.search("zebrafish")] == [micron]
    assert [r["id"] for r in idx.search("cryogenics")] == [micron]
    assert idx.search("photolithography") == []
    shutil.rmtree(folder)
    counts = idx.sync(store)
    assert counts["removed"] == 1
    assert idx.search("zebrafish") == [] and idx.count() == 2


def test_index_one_and_remove(tmp_path, store, mode):
    idx = make_index(tmp_path, mode)
    idx.sync(store)
    amat = ids_for(store, "Applied Materials")[0]
    store.update(amat, notes="wafer chuck thermal budget")
    idx.index_one(store, amat)
    assert [r["id"] for r in idx.search("chuck")] == [amat]
    idx.remove(amat)
    assert idx.search("chuck") == []
    assert idx.sync(store)["added"] == 1


def test_rebuild_gives_identical_results(tmp_path, store, mode):
    idx = make_index(tmp_path, mode)
    idx.sync(store)
    queries = ["engineer", "photolithography", "COMSOL", "tiny", "nguyen", "process control",
               "growing", "alert"]
    before = {q: idx.search(q) for q in queries}
    counts = idx.rebuild(store)
    assert counts["added"] == 3
    assert {q: idx.search(q) for q in queries} == before
    fresh = make_index(tmp_path, mode, name="other.sqlite3")
    fresh.sync(store)
    assert {q: fresh.search(q) for q in queries} == before


def test_fts_and_like_find_the_same_records(tmp_path, store):
    if not ix.fts5_available():
        pytest.skip("SQLite build has no FTS5")
    fts = make_index(tmp_path, "fts5", name="a.sqlite3")
    like = make_index(tmp_path, "like", name="b.sqlite3")
    fts.sync(store)
    like.sync(store)
    for q in ["engineer", "photolithography", "COMSOL", "fluent ansys", "tiny etch", "recruiter"]:
        assert sorted(r["id"] for r in fts.search(q)) == sorted(r["id"] for r in like.search(q)), q


def test_fts_ignores_diacritics(tmp_path, store):
    if not ix.fts5_available():
        pytest.skip("SQLite build has no FTS5")
    idx = make_index(tmp_path, "fts5")
    idx.sync(store)
    assert [r["id"] for r in idx.search("nguyen")] == ids_for(store, "Micron")
    assert [r["id"] for r in idx.search("ky su")] == ids_for(store, "Micron")


def test_fallback_when_fts5_missing(tmp_path, store, monkeypatch):
    monkeypatch.setattr(ix, "fts5_available", lambda: False)
    idx = Index(tmp_path / "i.sqlite3")
    assert idx.fts is False
    idx.sync(store)
    assert [r["id"] for r in idx.search("COMSOL")] == ids_for(store, "Applied Materials")


def test_cv_text_only_searched_when_asked(tmp_path, store, mode):
    seen = []

    def extract(path):
        seen.append(path.name)
        return "Skills: ellipsometry and wafer bonding"
    micron = ids_for(store, "Micron")[0]
    store.add_file(micron, b"%PDF-1.4\n%%EOF\n", "CV v3.pdf")
    store.add_file(micron, b"cover letter text", "letter.txt", kind="cover_letter")
    idx = make_index(tmp_path, mode, cv_text_fn=extract)
    idx.sync(store)
    assert seen == ["cv - CV v3.pdf"]                # only CVs, once
    assert idx.search("ellipsometry") == []
    res = idx.search("ellipsometry", include_cv=True)
    assert [r["id"] for r in res] == [micron] and res[0]["fields"] == ["cv_text"]
    idx.rebuild(store)                               # cached by hash: not extracted again
    assert seen == ["cv - CV v3.pdf"]
    assert [r["id"] for r in idx.search("bonding", include_cv=True)] == [micron]


def test_cv_text_extractor_errors_are_ignored(tmp_path, store, mode):
    micron = ids_for(store, "Micron")[0]
    store.add_file(micron, b"%PDF-1.4\n%%EOF\n", "cv.pdf")
    idx = make_index(tmp_path, mode, cv_text_fn=lambda p: 1 / 0)
    assert idx.sync(store)["added"] == 3


def test_set_cv_text(tmp_path, store, mode):
    micron = ids_for(store, "Micron")[0]
    sha = store.add_file(micron, b"%PDF-1.4\n%%EOF\n", "cv.pdf")["sha256"]
    idx = make_index(tmp_path, mode)
    idx.set_cv_text(sha, "Known for plasma etch")
    idx.sync(store)
    assert [r["id"] for r in idx.search("plasma", include_cv=True)] == [micron]


def test_data_folder_change_resets(tmp_path, store, mode):
    idx = make_index(tmp_path, mode)
    idx.sync(store)
    other = Store(tmp_path / "other data", clock=clock)
    counts = idx.sync(other)
    assert counts["added"] == 0 and idx.count() == 0
    assert idx.search("engineer") == []


def test_corrupt_index_file_is_recreated(tmp_path, store, mode):
    path = tmp_path / "broken.sqlite3"
    path.write_bytes(b"this is not a database" * 100)
    idx = Index(path, use_fts=(mode == "fts5"))
    idx.sync(store)
    assert idx.count() == 3


def test_reopen_existing_index(tmp_path, store, mode):
    idx = make_index(tmp_path, mode)
    idx.sync(store)
    idx.close()
    again = make_index(tmp_path, mode)
    assert again.sync(store)["unchanged"] == 3
    assert len(again.search("engineer")) == 2


def test_broken_record_is_not_indexed(tmp_path, store, mode):
    broken = store.applications_dir / "2026-01-01_x_y_0000"
    broken.mkdir()
    (broken / "application.json").write_text("{", encoding="utf-8")
    idx = make_index(tmp_path, mode)
    counts = idx.sync(store)
    assert counts["errors"] == 1 and counts["added"] == 3


def test_index_never_written_into_data_folder(tmp_path, store, mode):
    idx = make_index(tmp_path, mode)
    idx.sync(store)
    assert not list(store.root.rglob("*.sqlite3*"))
    with sqlite3.connect(idx.path) as con:
        assert con.execute("SELECT COUNT(*) FROM docs").fetchone()[0] == 3


def test_cv_text_with_cvtext_extractor(tmp_path, store, mode):
    """The real extractor (apptracker.cvtext) plugs into the index unchanged."""
    from apptracker import cvtext
    micron = ids_for(store, "Micron")[0]
    store.add_file(micron, b"Skills: spectroscopic ellipsometry\n", "cv.txt")
    idx = make_index(tmp_path, mode, cv_text_fn=lambda p: cvtext.extract_text(p)[0])
    idx.sync(store)
    assert [r["id"] for r in idx.search("ellipsometry", include_cv=True)] == [micron]


def test_sharp_s_and_case(tmp_path, store, mode):
    """Queries are lower-cased (not case-folded), so 'ß' still matches."""
    amat = ids_for(store, "Applied Materials")[0]
    store.update(amat, notes="Office in der Hauptstraße, MÜNCHEN")
    idx = make_index(tmp_path, mode)
    idx.sync(store)
    for q in ("Hauptstraße", "HAUPTSTRAßE", "münchen", "MÜNCHEN"):
        assert [r["id"] for r in idx.search(q)] == [amat], q
    assert ix.query_tokens("Straße STRASSE") == ["straße", "strasse"]


def test_bom_jd_is_indexed(tmp_path, store, mode):
    micron = ids_for(store, "Micron")[0]
    (store.folder_of(micron) / "job_description.md").write_text("Saved with BOM: quartz",
                                                                encoding="utf-8-sig")
    idx = make_index(tmp_path, mode)
    idx.sync(store)
    parts = idx.search("saved quartz")[0]["snippets"][0]["parts"]
    assert "\ufeff" not in "".join(p["text"] for p in parts)
