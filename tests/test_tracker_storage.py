"""apptracker.storage and apptracker.settings (TRACKER_SPEC 6, 8, 12 Storage).

Only tmp_path and generated sample files; never a real CV or the real data folder.
"""
from __future__ import annotations

import io
import json
import os
import re
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from apptracker import settings as st
from apptracker import storage
from apptracker.storage import (DataFolderError, DuplicateApplication, NotFound, Store,
                                UploadRejected)

JOB = {"id": "Micron:JR108640", "company": "Micron",
       "title": "Semiconductor Process Engineer - Photo", "location": "Boise, ID",
       "url": "https://micron.wd1.myworkdayjobs.com/x/job/JR108640", "posted": "2026-12-15",
       "category": "chipmakers", "tags": ["A"], "type": "Full-time", "is_new": True}


class Clock:
    def __init__(self, start=datetime(2026, 12, 20, 9, 10, 0)):
        self.t = start

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


def pdf_bytes(text="Sample CV") -> bytes:
    return (b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\n% " + text.encode() +
            b"\ntrailer<</Root 1 0 R>>\n%%EOF\n")


def docx_bytes(text="Sample CV") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", f"<w:document><w:t>{text}</w:t></w:document>")
    return buf.getvalue()


@pytest.fixture
def data_dir(tmp_path):
    # Non-ASCII on purpose: localized or synced Documents folders often have
    # accented or non-Latin names.
    return tmp_path / "Sync é" / "Docs ệ 文件" / "JobApplications"


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(data_dir, clock):
    return Store(data_dir, clock=clock)


# ---------------------------------------------------------------- data folder

def test_store_creates_layout_in_non_ascii_folder(store, data_dir):
    assert (data_dir / "applications").is_dir()
    assert (data_dir / "trash").is_dir()
    assert (data_dir / "backups").is_dir()
    rec = store.create_from_job(JOB)
    assert store.load(rec["id"])["job_id"] == JOB["id"]


def test_data_folder_inside_repo_or_git_checkout_is_refused(tmp_path):
    with pytest.raises(DataFolderError):
        Store(storage.REPO_ROOT / "JobApplications")
    with pytest.raises(DataFolderError):
        Store(storage.REPO_ROOT)
    fake_repo = tmp_path / "some repo"
    (fake_repo / ".git").mkdir(parents=True)
    with pytest.raises(DataFolderError):
        Store(fake_repo / "deep" / "JobApplications")
    worktree = tmp_path / "wt"
    worktree.mkdir()
    (worktree / ".git").write_text("gitdir: elsewhere/.git/worktrees/wt\n")
    with pytest.raises(DataFolderError):
        storage.check_data_folder(worktree / "JobApplications")
    with pytest.raises(DataFolderError):
        storage.check_data_folder("relative/path")
    with pytest.raises(DataFolderError):
        storage.check_data_folder("")


def test_data_folder_refused_with_injected_repo_root(tmp_path):
    repo = tmp_path / "semi-jobs"
    repo.mkdir()
    with pytest.raises(DataFolderError):
        storage.check_data_folder(repo / "x" / ".." / "JobApplications", repo_root=repo)
    assert storage.check_data_folder(tmp_path / "elsewhere", repo_root=repo) == \
        (tmp_path / "elsewhere").resolve()


# ---------------------------------------------------------------- create / edit

def test_create_from_job_schema(store, clock):
    rec = store.create_from_job(JOB)
    assert re.fullmatch(r"[0-9a-f-]{36}", rec["id"])
    assert rec["source"] == "scraped" and rec["job_id"] == "Micron:JR108640"
    assert rec["status"] == "Saved" and rec["date_applied"] is None
    assert rec["status_history"] == [{"status": "Saved", "at": "2026-12-20T09:10:00", "note": ""}]
    snap = rec["job_snapshot"]
    assert snap["company"] == "Micron" and snap["tags"] == ["A"] and snap["posted"] == "2026-12-15"
    assert "is_new" not in snap
    assert rec["jd"] == {"file": None, "fetched_from": None, "fetched_at": None,
                         "edited": False, "missing": True}
    assert rec["files"] == [] and rec["follow_up"] is None and rec["snooze_until"] is None
    assert rec["posting_closed_on"] is None
    folder = store.folder_of(rec["id"])
    assert folder.name == f"2026-12-20_Micron_Semiconductor-Process-Engineer-Photo_{rec['id'][:4]}"
    on_disk = json.loads((folder / "application.json").read_text(encoding="utf-8"))
    assert on_disk == rec


def test_create_applied_directly_sets_date(store):
    rec = store.create_from_job(JOB, status="Applied", on=date(2026, 12, 1))
    assert rec["date_applied"] == "2026-12-01"
    assert rec["status_history"][0]["at"].startswith("2026-12-01T")
    assert store.folder_of(rec["id"]).name.startswith("2026-12-01_")


def test_duplicate_job_id_refused(store):
    rec = store.create_from_job(JOB)
    with pytest.raises(DuplicateApplication) as e:
        store.create_from_job(dict(JOB))
    assert e.value.app_id == rec["id"]
    with pytest.raises(ValueError):
        store.create_from_job({"title": "no id"})


def test_create_manual(store):
    rec = store.create_manual(company="Tiny Fab Co", title="Process Engineer",
                              url="https://example.com/jobs/1", location="Austin, TX")
    assert rec["job_id"] is None and rec["source"] == "manual"
    assert rec["job_snapshot"]["url"] == "https://example.com/jobs/1"
    with pytest.raises(ValueError):
        store.create_manual(company="", title="x")
    with pytest.raises(ValueError):
        store.create_manual(company="A", title="B", url="javascript:alert(1)")


def test_update_fields(store, clock):
    rec = store.create_from_job(JOB)
    clock.advance(hours=1)
    out = store.update(rec["id"], notes="Called <b>Ann</b>", contact="ann@example.com",
                       follow_up="2026-12-30")
    assert out["notes"] == "Called <b>Ann</b>" and out["follow_up"] == "2026-12-30"
    assert out["updated_at"] == "2026-12-20T10:10:00"
    assert store.load(rec["id"]) == out
    with pytest.raises(ValueError):
        store.update(rec["id"], status="Offer")          # status only via set_status
    with pytest.raises(ValueError):
        store.update(rec["id"], follow_up="next week")
    out = store.update(rec["id"], follow_up=None)
    assert out["follow_up"] is None


def test_status_history_and_interview(store, clock):
    rec = store.create_from_job(JOB)
    clock.advance(days=2)
    rec = store.set_status(rec["id"], "Applied")
    assert rec["date_applied"] == "2026-12-22"
    clock.advance(days=5)
    rec = store.set_status(rec["id"], "Interview", interview_at="2027-01-05T14:00",
                           note="phone screen")
    assert [h["status"] for h in rec["status_history"]] == ["Saved", "Applied", "Interview"]
    assert rec["status_history"][-1] == {"status": "Interview", "at": "2026-12-27T09:10:00",
                                         "note": "phone screen", "interview_at": "2027-01-05T14:00"}
    # same status again without anything new: no entry
    assert len(store.set_status(rec["id"], "Interview")["status_history"]) == 3
    # a second round is a new entry
    rec = store.set_status(rec["id"], "Interview", interview_at="2027-01-12T10:00")
    assert len(rec["status_history"]) == 4 and rec["date_applied"] == "2026-12-22"
    with pytest.raises(ValueError):
        store.set_status(rec["id"], "Hired")
    with pytest.raises(ValueError):
        store.set_status(rec["id"], "Offer", interview_at="2027-01-05T14:00")
    with pytest.raises(ValueError):
        store.set_status(rec["id"], "Interview", interview_at="tomorrow")


def test_status_change_clears_snooze_and_snooze_helper(store, clock):
    rec = store.create_from_job(JOB, status="Applied")
    rec = store.snooze(rec["id"], 7)
    assert rec["snooze_until"] == "2026-12-27"
    rec = store.set_status(rec["id"], "Assessment")
    assert rec["snooze_until"] is None


def test_link_job_keeps_history_and_logs(store, clock):
    rec = store.create_from_job(JOB, status="Applied")
    new = dict(JOB, id="Micron:JR200001", title="Process Engineer, Photo")
    clock.advance(days=1)
    out = store.link_job(rec["id"], new)
    assert out["job_id"] == "Micron:JR200001"
    assert out["status_history"] == rec["status_history"]
    assert out["job_links"][0]["from"] == "Micron:JR108640"
    assert out["job_links"][0]["to"] == "Micron:JR200001"
    assert out["job_links"][0]["previous_snapshot"]["title"] == JOB["title"]
    assert out["job_snapshot"]["title"] == "Process Engineer, Photo"
    other = store.create_from_job(dict(JOB, id="Micron:OTHER1"))
    with pytest.raises(DuplicateApplication):
        store.link_job(other["id"], new)


# ---------------------------------------------------------------- JD

def test_save_jd_and_missing(store, clock):
    rec = store.create_from_job(JOB)
    assert store.read_jd(rec["id"]) is None
    rec = store.mark_jd_missing(rec["id"])
    assert rec["jd"]["missing"] is True
    out = store.save_jd(rec["id"], "# Role\n\n- Photo litho\n", html="<h1>Role</h1>",
                        fetched_from="workday")
    assert out["jd"] == {"file": "job_description.md", "fetched_from": "workday",
                         "fetched_at": "2026-12-20T09:10:00", "edited": False, "missing": False}
    folder = store.folder_of(rec["id"])
    assert (folder / "job_description.html").read_text(encoding="utf-8") == "<h1>Role</h1>"
    assert store.read_jd(rec["id"]).startswith("# Role")
    out = store.save_jd(rec["id"], "pasted text ệ", edited=True)
    assert out["jd"]["edited"] is True and out["jd"]["fetched_from"] is None
    assert store.read_jd(rec["id"]) == "pasted text ệ"
    # a saved JD is not flagged missing again
    assert store.mark_jd_missing(rec["id"])["jd"]["missing"] is False
    with pytest.raises(ValueError):
        store.save_jd(rec["id"], "   ")


# ---------------------------------------------------------------- files

def test_add_file_copies_never_moves(store, tmp_path):
    rec = store.create_from_job(JOB, status="Applied")
    src = tmp_path / "my cvs" / "CV_v3_packaging.pdf"
    src.parent.mkdir()
    src.write_bytes(pdf_bytes())
    before = (src.read_bytes(), src.stat().st_mtime_ns)
    entry = store.add_file(rec["id"], src)
    assert src.exists() and (src.read_bytes(), src.stat().st_mtime_ns) == before
    assert entry["file"] == "cv - CV_v3_packaging.pdf"
    assert entry["original_name"] == "CV_v3_packaging.pdf" and entry["kind"] == "cv"
    assert entry["sha256"] == storage.sha256_file(src)
    copy_path = store.folder_of(rec["id"]) / entry["file"]
    assert copy_path.read_bytes() == src.read_bytes()
    assert store.load(rec["id"])["files"] == [entry]
    # same name again: no overwrite
    entry2 = store.add_file(rec["id"], src)
    assert entry2["file"] == "cv - CV_v3_packaging (2).pdf"
    # other kinds, from bytes and from a stream
    e3 = store.add_file(rec["id"], docx_bytes(), "Cover Letter.docx", kind="cover_letter")
    assert e3["file"] == "cover letter - Cover Letter.docx"
    e4 = store.add_file(rec["id"], io.BytesIO(b"plain notes\n"), "notes.txt", kind="other")
    assert e4["file"] == "file - notes.txt" and e4["size"] == 12
    with pytest.raises(ValueError):
        store.add_file(rec["id"], b"x", "a.txt", kind="photo")
    leftovers = [p.name for p in store.folder_of(rec["id"]).iterdir() if p.name.startswith(".tmp-")]
    assert leftovers == []


@pytest.mark.parametrize("name,data", [
    ("cv.pdf", pdf_bytes()),
    ("cv.docx", docx_bytes()),
    ("cv.odt", docx_bytes()),
    ("cv.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 100),
    ("cv.rtf", b"{\\rtf1\\ansi Sample CV}"),
    ("cv.txt", "Kỹ sư quy trình\n".encode("utf-8")),
    ("cv.md", b"# CV\n"),
    ("cv.TXT", "\ufeffhello".encode("utf-16")),
])
def test_allowed_types(store, name, data):
    rec = store.create_from_job(JOB)
    assert store.add_file(rec["id"], data, name)["sha256"]


@pytest.mark.parametrize("name,data", [
    ("cv.exe", b"MZ\x90\x00"),
    ("cv.html", b"<html><script>alert(1)</script>"),
    ("cv", b"%PDF-1.4"),
    ("cv.pdf", docx_bytes()),                      # bytes don't match the extension
    ("cv.docx", pdf_bytes()),
    ("cv.doc", b"plain text pretending"),
    ("cv.rtf", b"not rtf"),
    ("cv.txt", b"MZ\x90\x00\x03\x00binary"),
    ("cv.txt", b"abc\x00def"),
    ("cv.pdf", b""),
])
def test_rejected_types(store, name, data):
    rec = store.create_from_job(JOB)
    with pytest.raises(UploadRejected):
        store.add_file(rec["id"], data, name)
    assert store.load(rec["id"])["files"] == []
    assert [p.name for p in store.folder_of(rec["id"]).iterdir()] == ["application.json"]


def test_size_limit_enforced_for_paths_and_streams(store, tmp_path):
    rec = store.create_from_job(JOB)
    big = tmp_path / "big.pdf"
    with open(big, "wb") as f:
        f.write(pdf_bytes())
        f.truncate(storage.MAX_UPLOAD_BYTES + 1)
    with pytest.raises(UploadRejected):
        store.add_file(rec["id"], big)
    with open(big, "rb") as f:                     # unknown size: stopped while copying
        with pytest.raises(UploadRejected):
            store.add_file(rec["id"], f, "big.pdf")
    folder = store.folder_of(rec["id"])
    assert [p.name for p in folder.iterdir()] == ["application.json"]
    ok = tmp_path / "ok.pdf"
    with open(ok, "wb") as f:
        f.write(pdf_bytes())
        f.truncate(storage.MAX_UPLOAD_BYTES)
    assert store.add_file(rec["id"], ok)["size"] == storage.MAX_UPLOAD_BYTES


def test_duplicate_cv_lookup_by_hash(store, tmp_path):
    cv = tmp_path / "CV v3 – packaging.pdf"
    cv.write_bytes(pdf_bytes("v3"))
    other = tmp_path / "CV v4.pdf"
    other.write_bytes(pdf_bytes("v4"))
    ids = [store.create_from_job(dict(JOB, id=f"Micron:{n}"))["id"] for n in range(4)]
    for app_id in ids[:3]:
        sha = store.add_file(app_id, cv)["sha256"]
    store.add_file(ids[3], other)
    uses = store.find_by_sha256(sha, exclude_app=ids[0])
    assert sorted(u["app_id"] for u in uses) == sorted(ids[1:3])
    assert all(u["original_name"] == "CV v3 – packaging.pdf" for u in uses)
    assert len(store.find_by_sha256(sha.upper())) == 3
    assert store.find_by_sha256("not-a-hash") == []
    groups = storage.files_by_hash(store.list_all())
    assert sorted(len(v) for v in groups.values()) == [1, 3]


def test_remove_file_goes_to_trash(store, tmp_path):
    rec = store.create_from_job(JOB)
    entry = store.add_file(rec["id"], pdf_bytes(), "cv.pdf")
    folder = store.folder_of(rec["id"])
    out = store.remove_file(rec["id"], entry["file"])
    assert out["files"] == [] and store.load(rec["id"])["files"] == []
    assert not (folder / entry["file"]).exists()
    assert (store.trash_dir / f"{folder.name} - files" / "cv - cv.pdf").is_file()
    # the same name again does not overwrite the first one in the trash
    entry = store.add_file(rec["id"], pdf_bytes("2"), "cv.pdf")
    store.remove_file(rec["id"], entry["file"])
    assert sorted(p.name for p in (store.trash_dir / f"{folder.name} - files").iterdir()) == \
        ["cv - cv (2).pdf", "cv - cv.pdf"]
    with pytest.raises(ValueError):
        store.remove_file(rec["id"], "application.json")


# ---------------------------------------------------------------- names

@pytest.mark.parametrize("company,title", [
    ('Micron <Tech>', 'Engineer: "Etch" | Photo? * / \\ test'),
    ("🚀🔥 Startup™", "👩‍🔬 Process Engineer 🎉"),
    ("CON", "NUL"),
    ("A" * 200, "B" * 300),
    ("", ""),
    ("Café Lumière", "Kỹ sư quy trình bán dẫn"),
    ("Line\nbreak\x00\x1f", "tab\there\u200b\ud800"),
    ("...", "   ..  "),
])
def test_folder_name_is_windows_safe(store, company, title):
    name = storage.folder_name(date(2026, 12, 22), company, title, "7f3a9c2e")
    assert len(name) <= 60
    assert re.fullmatch(r"2026-12-22_.+_.+_7f3a", name)
    assert not set(name) & set('<>:"/\\|?*')
    assert all(ord(c) >= 32 for c in name)
    assert not name.endswith((".", " "))
    assert name.split(".")[0].upper() not in ("CON", "NUL", "PRN", "AUX")
    name.encode("utf-8")                           # no lone surrogates
    assert "🚀" not in name and "\u200d" not in name
    # and it really is creatable
    rec = store.create_manual(company=company or "x", title=title or "y")
    assert store.folder_of(rec["id"]).is_dir()


def test_folder_name_keeps_unicode_letters():
    name = storage.folder_name("2026-12-22", "Café Lumière", "Kỹ sư", "abcd")
    assert name == "2026-12-22_Café-Lumière_Kỹ-sư_abcd"
    assert storage.folder_name("2026-12-22", "", "", "zz") == "2026-12-22_unknown_untitled_zz"
    with pytest.raises(ValueError):
        storage.folder_name("22/12/2026", "a", "b", "abcd")


@pytest.mark.parametrize("raw,expected", [
    ("CV_v3_packaging.pdf", "CV_v3_packaging.pdf"),
    ("..\\..\\Windows\\evil.pdf", "evil.pdf"),
    ("../../etc/passwd.txt", "passwd.txt"),
    ("CON.pdf", "_CON.pdf"),
    ("lpt1.txt", "_lpt1.txt"),
    ("nul", "_nul"),
    ('a<b>c:d"e|f?g*h.pdf', "a_b_c_d_e_f_g_h.pdf"),
    ("CV 🚀.pdf", "CV.pdf"),
    ("   ", "file"),
    (".pdf", "pdf"),
])
def test_safe_filename(raw, expected):
    assert storage.safe_filename(raw) == expected


def test_safe_filename_long_keeps_extension():
    out = storage.safe_filename("x" * 400 + ".docx")
    assert out.endswith(".docx") and len(out) <= storage.FILE_NAME_MAX


# ---------------------------------------------------------------- path traversal

@pytest.mark.parametrize("name", [
    "../application.json", "..\\application.json", "..", ".", "", "/etc/passwd",
    "C:\\Windows\\win.ini", "C:win.ini", "sub/cv.pdf", "cv.pdf\x00.txt", " cv - a.pdf",
    "%2e%2e/x", "missing.pdf",
])
def test_resolve_file_blocks_traversal(store, name):
    rec = store.create_from_job(JOB)
    store.add_file(rec["id"], pdf_bytes(), "a.pdf")
    with pytest.raises(NotFound):
        store.resolve_file(rec["id"], name)


def test_resolve_file_other_application_not_reachable(store):
    a = store.create_from_job(JOB)
    b = store.create_from_job(dict(JOB, id="Micron:2"))
    entry = store.add_file(a["id"], pdf_bytes(), "a.pdf")
    assert store.resolve_file(a["id"], entry["file"]).is_file()
    with pytest.raises(NotFound):
        store.resolve_file(b["id"], entry["file"])
    with pytest.raises(NotFound):
        store.resolve_file(b["id"], f"../{store.folder_of(a['id']).name}/{entry['file']}")
    with pytest.raises(NotFound):
        store.folder_of("../../etc")
    with pytest.raises(NotFound):
        store.load("00000000-0000-0000-0000-000000000000")


# ---------------------------------------------------------------- delete, list, external edits

def test_delete_moves_to_trash(store):
    rec = store.create_from_job(JOB)
    store.add_file(rec["id"], pdf_bytes(), "cv.pdf")
    folder = store.folder_of(rec["id"])
    dest = store.delete(rec["id"])
    assert not folder.exists() and dest.parent == store.trash_dir
    assert (dest / "cv - cv.pdf").is_file() and (dest / "application.json").is_file()
    assert store.list_all() == []
    with pytest.raises(NotFound):
        store.load(rec["id"])


def test_list_all_skips_broken_and_sees_external_changes(store):
    a = store.create_from_job(JOB)
    b = store.create_from_job(dict(JOB, id="Micron:2"))
    broken = store.applications_dir / "2026-01-01_broken_x_0000"
    broken.mkdir()
    (broken / "application.json").write_text("{not json", encoding="utf-8")
    (store.applications_dir / "stray-folder").mkdir()
    good, bad = store.scan()
    assert {r["id"] for _, r in good} == {a["id"], b["id"]} and len(bad) == 1
    # an edit made outside the app is what load() returns
    path = store.folder_of(a["id"]) / "application.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["notes"] = "edited in Notepad"
    del data["snooze_until"]                       # older/hand-edited files still load
    path.write_text(json.dumps(data), encoding="utf-8")
    assert store.load(a["id"])["notes"] == "edited in Notepad"
    assert store.load(a["id"])["snooze_until"] is None


def test_folder_renamed_outside_app_is_found(store):
    rec = store.create_from_job(JOB)
    folder = store.folder_of(rec["id"])
    folder.rename(folder.with_name("renamed by hand"))
    assert store.folder_of(rec["id"]).name == "renamed by hand"


# ---------------------------------------------------------------- atomic writes

def test_atomic_write_keeps_old_content_on_failure(tmp_path, monkeypatch):
    target = tmp_path / "Docs ệ 文件" / "application.json"
    storage.atomic_write_json(target, {"v": 1})

    def boom(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(storage.os, "replace", boom)
    with pytest.raises(OSError):
        storage.atomic_write_json(target, {"v": 2})
    monkeypatch.undo()
    assert json.loads(target.read_text(encoding="utf-8")) == {"v": 1}
    assert [p.name for p in target.parent.iterdir()] == ["application.json"]


def test_atomic_write_retries_transient_lock(tmp_path, monkeypatch):
    target = tmp_path / "a.json"
    real = os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError("locked by OneDrive")
        return real(src, dst)
    monkeypatch.setattr(storage.os, "replace", flaky)
    monkeypatch.setattr(storage.time, "sleep", lambda s: None)
    storage.atomic_write_json(target, {"ok": True})
    assert json.loads(target.read_text(encoding="utf-8")) == {"ok": True}


def test_failed_record_save_leaves_record_intact(store, monkeypatch):
    rec = store.create_from_job(JOB)
    monkeypatch.setattr(storage, "atomic_write_json",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("boom")))
    with pytest.raises(OSError):
        store.update(rec["id"], notes="lost")
    monkeypatch.undo()
    assert store.load(rec["id"]) == rec


# ---------------------------------------------------------------- settings

def test_settings_defaults_and_round_trip(tmp_path, data_dir):
    path = tmp_path / "app" / "settings.json"
    assert not st.exists(path)
    s = st.load(path)
    assert s.pages_url == "https://nguyendangdrexel.github.io/semi-jobs/"
    assert s.statuses == ["Saved", "Applied", "Assessment", "Interview", "Offer", "Rejected",
                          "Withdrawn", "No response"]
    assert s.stale_days == 21 and s.cv_names == {}
    assert s.data_folder.endswith("JobApplications")
    s.data_folder = str(data_dir)
    sha = "a" * 64
    s.cv_names = {sha.upper(): "CV v3 – packaging"}
    s.extra = {"tour_done": True}
    saved = st.save(s, path)
    assert saved.cv_names == {sha: "CV v3 – packaging"}
    again = st.load(path)
    assert again == saved and again.extra == {"tour_done": True}
    assert st.exists(path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["data_folder"] == str(data_dir.resolve()) and raw["tour_done"] is True


@pytest.mark.parametrize("change", [
    {"data_folder": str(storage.REPO_ROOT / "JobApplications")},
    {"data_folder": "relative"},
    {"pages_url": "http://example.com/"},
    {"pages_url": "javascript:alert(1)"},
    {"statuses": []},
    {"statuses": ["Saved", "Saved", "Applied"]},
    {"statuses": ["Applied", "Interview"]},
    {"statuses": ["Saved", "Applied", ""]},
    {"stale_days": 0},
    {"stale_days": "21"},
    {"stale_days": True},
    {"cv_names": {"nothex": "x"}},
    {"cv_names": {"b" * 64: "x" * 101}},
    {"jobs_data_dir": "site/data"},
])
def test_settings_validation(tmp_path, data_dir, change):
    s = st.Settings(data_folder=str(data_dir))
    for k, v in change.items():
        setattr(s, k, v)
    with pytest.raises(st.SettingsError):
        st.save(s, tmp_path / "settings.json")
    assert not (tmp_path / "settings.json").exists()


def test_settings_pages_url_gets_trailing_slash(tmp_path, data_dir):
    s = st.Settings(data_folder=str(data_dir), pages_url="https://example.github.io/semi-jobs")
    assert st.validate(s).pages_url == "https://example.github.io/semi-jobs/"


def test_corrupt_settings_file_is_kept_and_defaults_used(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{oops", encoding="utf-8")
    s = st.load(path)
    assert s.stale_days == 21
    assert not path.exists()
    assert len(list(tmp_path.glob("settings.json.corrupt-*"))) == 1


def test_app_dir_override(monkeypatch, tmp_path):
    monkeypatch.setenv(st.ENV_HOME, str(tmp_path / "app ệ 文件"))
    assert st.settings_path() == tmp_path / "app ệ 文件" / "settings.json"
    assert st.index_path() == tmp_path / "app ệ 文件" / "index.sqlite3"
    monkeypatch.delenv(st.ENV_HOME)
    assert st.app_dir().name == "apptracker"
    assert not storage._is_within(st.app_dir().resolve(), storage.REPO_ROOT)


def test_main_checkout_root_from_worktree(tmp_path):
    main = tmp_path / "semi-jobs"
    (main / ".git" / "worktrees" / "tracker").mkdir(parents=True)
    (main / "site" / "data").mkdir(parents=True)
    wt = tmp_path / "semi-jobs-tracker"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'tracker'}\n",
                             encoding="utf-8")
    assert st.main_checkout_root(wt) == main
    assert st.main_checkout_root(main) == main
    s = st.Settings(data_folder="x", jobs_data_dir=str(tmp_path / "custom"))
    assert s.jobs_dir() == tmp_path / "custom"


# ---------------------------------------------------------------- review fixes (T1)

def _tree(path: Path) -> list[str]:
    return sorted(str(p.relative_to(path)) for p in path.rglob("*"))


@pytest.mark.skipif(os.name != "nt", reason="only Windows refuses to move an open file")
def test_delete_with_open_file_changes_nothing(store):
    rec = store.create_from_job(JOB)
    store.save_jd(rec["id"], "JD")
    entry = store.add_file(rec["id"], pdf_bytes(), "cv.pdf")
    folder = store.folder_of(rec["id"])
    before = _tree(store.root)
    with open(folder / entry["file"], "rb"):          # like a PDF viewer holding the CV
        with pytest.raises(storage.FileInUse, match="open in another program"):
            store.delete(rec["id"])
        with pytest.raises(storage.FileInUse):
            store.remove_file(rec["id"], entry["file"])
    assert _tree(store.root) == before
    assert [r["id"] for r in store.list_all()] == [rec["id"]]
    assert store.load(rec["id"])["files"] == [entry]
    dest = store.delete(rec["id"])                     # closed now: works
    assert (dest / "application.json").is_file() and (dest / entry["file"]).is_file()


def test_locked_move_raises_file_in_use_and_changes_nothing(store, monkeypatch):
    """Any OS: a rename refused with PermissionError is retried, then reported."""
    rec = store.create_from_job(JOB)
    entry = store.add_file(rec["id"], pdf_bytes(), "cv.pdf")
    before = _tree(store.root)
    calls = []

    def locked(src, dst):
        calls.append(src)
        raise PermissionError(32, "being used by another process")
    monkeypatch.setattr(storage.os, "rename", locked)
    monkeypatch.setattr(storage.time, "sleep", lambda s: None)
    with pytest.raises(storage.FileInUse):
        store.delete(rec["id"])
    with pytest.raises(storage.FileInUse):
        store.remove_file(rec["id"], entry["file"])
    assert len(calls) == 10                            # 5 tries each
    assert _tree(store.root) == before
    assert store.load(rec["id"])["files"] == [entry]


def test_move_never_copies(store, monkeypatch):
    import shutil
    monkeypatch.setattr(shutil, "copytree", lambda *a, **k: pytest.fail("copied"))
    monkeypatch.setattr(shutil, "copy2", lambda *a, **k: pytest.fail("copied"))
    rec = store.create_from_job(JOB)
    entry = store.add_file(rec["id"], pdf_bytes(), "cv.pdf")
    store.remove_file(rec["id"], entry["file"])
    store.delete(rec["id"])


def test_remove_file_restores_file_if_record_save_fails(store, monkeypatch):
    rec = store.create_from_job(JOB)
    entry = store.add_file(rec["id"], pdf_bytes(), "cv.pdf")
    folder = store.folder_of(rec["id"])
    monkeypatch.setattr(storage, "atomic_write_json",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        store.remove_file(rec["id"], entry["file"])
    monkeypatch.undo()
    assert (folder / entry["file"]).is_file()
    assert store.load(rec["id"])["files"] == [entry]


def test_delete_twice_same_name_in_trash(store, clock):
    a = store.create_from_job(JOB)
    name = store.folder_of(a["id"]).name
    d1 = store.delete(a["id"])
    (store.applications_dir / name).mkdir()
    (store.applications_dir / name / "application.json").write_text(
        json.dumps({"id": a["id"]}), encoding="utf-8")
    d2 = store.delete(a["id"])
    assert d1.name == name and d2.name == f"{name} (20261220-091000)"
    assert len(d2.name) <= storage.TRASH_NAME_MAX


def test_bom_in_hand_edited_json_is_read(store, tmp_path):
    rec = store.create_from_job(JOB)
    path = store.folder_of(rec["id"]) / "application.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["notes"] = "edited by hand"
    path.write_text(json.dumps(data), encoding="utf-8-sig")   # PowerShell 5 adds a BOM
    store._folders.clear()
    good, bad = store.scan()
    assert len(good) == 1 and bad == []
    assert store.load(rec["id"])["notes"] == "edited by hand"
    assert store.update(rec["id"], contact="x")["notes"] == "edited by hand"
    (store.folder_of(rec["id"]) / "job_description.md").write_text("JD", encoding="utf-8-sig")
    assert store.read_jd(rec["id"]) == "JD"
    spath = tmp_path / "settings.json"
    spath.write_text(json.dumps({"stale_days": 30}), encoding="utf-8-sig")
    assert st.load(spath).stale_days == 30 and spath.exists()


def test_snapshot_urls_must_be_web_links(store):
    m = store.create_manual(company="A", title="B", url="https://ok.example/")
    for bad in ("javascript:alert(document.domain)", "data:text/html,x", "file:///C:/x",
                " javascript:alert(1)", "https://bad url"):
        with pytest.raises(ValueError):
            store.update(m["id"], job_snapshot={"url": bad})
    assert store.load(m["id"])["job_snapshot"]["url"] == "https://ok.example/"
    assert store.update(m["id"], job_snapshot={"url": ""})["job_snapshot"]["url"] is None
    out = store.update(m["id"], job_snapshot={"url": "http://new.example/x", "title": "C"})
    assert out["job_snapshot"]["url"] == "http://new.example/x"
    # a hostile url from a feed is dropped, not stored
    rec = store.create_from_job(dict(JOB, url="javascript:alert(1)"))
    assert rec["job_snapshot"]["url"] is None
    linked = store.link_job(rec["id"], dict(JOB, id="Micron:NEW", url="vbscript:x"))
    assert linked["job_snapshot"]["url"] is None


def test_data_folder_containing_the_repo_is_refused(tmp_path):
    with pytest.raises(DataFolderError, match="contain the repo"):
        storage.check_data_folder(storage.REPO_ROOT.parent)
    repo = tmp_path / "work" / "semi-jobs"
    repo.mkdir(parents=True)
    for p in (tmp_path / "work", tmp_path):
        with pytest.raises(DataFolderError, match="contain the repo"):
            storage.check_data_folder(p, repo_root=repo)
    assert storage.check_data_folder(tmp_path / "work" / "data", repo_root=repo)


def test_data_folder_containing_the_main_checkout_is_refused(tmp_path):
    main = tmp_path / "parent" / "semi-jobs"
    (main / ".git" / "worktrees" / "tracker").mkdir(parents=True)
    (main / "site").mkdir()
    wt = tmp_path / "elsewhere" / "semi-jobs-tracker"
    wt.mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'tracker'}\n",
                             encoding="utf-8")
    with pytest.raises(DataFolderError, match="contain the repo"):
        storage.check_data_folder(tmp_path / "parent", repo_root=wt)
    with pytest.raises(DataFolderError):
        storage.check_data_folder(main / "JobApplications", repo_root=wt)
    assert storage.check_data_folder(tmp_path / "elsewhere" / "data", repo_root=wt)


def test_too_long_data_folder_is_refused(tmp_path):
    base = str(tmp_path / "x")
    long_root = base + "y" * (storage.MAX_DATA_FOLDER_LEN + 1 - len(base))
    assert len(long_root) == storage.MAX_DATA_FOLDER_LEN + 1
    with pytest.raises(DataFolderError, match="260 characters"):
        Store(long_root)
    assert not Path(long_root).exists()
    with pytest.raises(st.SettingsError, match="at most 131"):
        st.validate(st.Settings(data_folder=long_root))


def test_longest_allowed_data_folder_keeps_every_path_short(tmp_path, clock):
    base = str(tmp_path / "Docs ệ ")
    if len(base) > storage.MAX_DATA_FOLDER_LEN - 5:
        pytest.skip("temp dir path too long for this check")
    root = Path(base + "z" * (storage.MAX_DATA_FOLDER_LEN - len(base)))
    assert len(str(root)) == storage.MAX_DATA_FOLDER_LEN
    s = Store(root, clock=clock)
    assert s.file_name_max == storage.MIN_FILE_NAME
    rec = s.create_from_job({"id": "A:1", "company": "C" * 40, "title": "T" * 80})
    long_name = "ệ" * 120 + ".pdf"
    paths = []
    for _ in range(3):
        e = s.add_file(rec["id"], pdf_bytes(), long_name)
        assert e["file"].endswith(".pdf") and e["original_name"] == long_name
        paths.append(s.folder_of(rec["id"]) / e["file"])
        s.remove_file(rec["id"], e["file"])
    s.add_file(rec["id"], pdf_bytes(), long_name, kind="cover_letter")
    s.save_jd(rec["id"], "JD", html="<p>JD</p>")
    for i in range(12):                               # folder-name collisions stay short
        s.create_from_job({"id": f"A:{i + 2}", "company": "C" * 40, "title": "T" * 80})
    s.delete(rec["id"])
    every = list(root.rglob("*"))
    assert every and max(len(str(p)) for p in every) <= storage.WIN_MAX_PATH
    assert all(len(p.name) <= storage.FOLDER_NAME_MAX
               for p in s.applications_dir.iterdir())


def test_file_names_fit_utf8_byte_limit():
    out = storage.safe_filename("ệ" * 120 + ".pdf")
    assert out.endswith(".pdf") and len(out.encode("utf-8")) <= storage.FILE_NAME_MAX_BYTES


@pytest.mark.parametrize("head,ok", [
    (b"%PDF-1.7\n", True),
    (b"\xef\xbb\xbf%PDF-1.4\n", True),
    (b"\r\n  %PDF-1.4\n", True),
    (b"<html>" + b" " * 100 + b"%PDF-1.4", False),
    (b"MZ\x90\x00%PDF-1.4", False),
    (b"\x00%PDF-1.4", False),
    (b"%PDF", False),
])
def test_pdf_sniff_requires_header_at_start(head, ok):
    assert storage.sniff_ok(".pdf", head) is ok
