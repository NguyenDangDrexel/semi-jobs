"""T5a (TRACKER_SPEC 9, 11): launchers, interview_at on create, the data-folder
move check, and the README "Tracker" section.

tmp_path and generated data only; never the real data folder or the network.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from apptracker import settings as st  # noqa: E402
from apptracker import storage  # noqa: E402
from tests.test_tracker_api import (  # noqa: E402
    Clock, Env, FakeJD, PORT, BASE, TOKEN, create)
from apptracker import cvtext  # noqa: E402
from apptracker.api import create_app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

REPO = storage.REPO_ROOT
BAT = REPO / "Start Tracker.bat"
COMMAND = REPO / "Start Tracker.command"
README = REPO / "README.md"


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def make_client(env):
    clients = []

    def make(**kw):
        options = dict(port=PORT, token=TOKEN, home=env.home, clock=Clock(), jd_fetch=FakeJD(),
                       cv_extract=cvtext.extract_text, opener=lambda p: None, report_delay=0)
        options.update(kw)
        c = TestClient(create_app(**options), base_url=BASE, headers={"X-Tracker-Token": TOKEN})
        c.__enter__()
        clients.append(c)
        return c

    yield make
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture
def client(make_client):
    return make_client()


def saved_settings(env) -> dict:
    return json.loads((env.home / st.SETTINGS_FILE).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- interview_at on create

def test_create_straight_to_interview_makes_one_history_entry(client, env):
    out = create(client, status="Interview", interview_at="2026-12-28T10:00",
                 note="phone screen")
    app = out["application"]
    assert app["status"] == "Interview"
    assert len(app["status_history"]) == 1
    entry = app["status_history"][0]
    assert entry["status"] == "Interview" and entry["interview_at"] == "2026-12-28T10:00"
    assert entry["note"] == "phone screen"
    assert app["date_applied"] == "2026-12-22"
    folder = env.data / "applications" / app["folder"]
    on_disk = json.loads((folder / "application.json").read_text(encoding="utf-8"))
    assert on_disk["status_history"] == app["status_history"]
    kinds = [i["kind"] for i in client.get("/api/attention").json()["items"]]
    assert "interview_soon" in kinds


def test_create_interview_without_a_time_is_fine(client):
    app = create(client, status="Interview")["application"]
    assert len(app["status_history"]) == 1 and "interview_at" not in app["status_history"][0]
    app = create(client, job_id="Micron:JR200001", status="Interview", interview_at="")["application"]
    assert "interview_at" not in app["status_history"][0]


@pytest.mark.parametrize("body", [
    {"status": "Applied", "interview_at": "2026-12-30T10:00"},
    {"interview_at": "2026-12-30T10:00"},                        # default status Saved
    {"status": "Interview", "interview_at": "soon"},
    {"status": "Interview", "interview_at": "2026-12-30"},       # no time
    {"status": "Interview", "interview_at": 5},
])
def test_create_rejects_a_bad_interview_at_before_creating(client, env, body):
    r = client.post("/api/applications", json={"job_id": "Micron:JR108640", **body})
    assert r.status_code == 400, r.text
    assert "interview_at" in r.json()["error"]
    assert client.get("/api/applications").json()["applications"] == []


def _record_writes(monkeypatch) -> list[Path]:
    writes: list[Path] = []
    real = storage.atomic_write_json

    def spy(path, data):
        if Path(path).name == storage.RECORD_FILE:
            writes.append(Path(path))
        return real(path, data)
    monkeypatch.setattr(storage, "atomic_write_json", spy)
    return writes


def test_create_with_interview_at_is_one_write(client, monkeypatch):
    writes = _record_writes(monkeypatch)
    app = create(client, status="Interview", interview_at="2026-12-28T10:00",
                 fetch_jd=False)["application"]
    assert len(writes) == 1                        # application.json written once
    assert app["status_history"][0]["interview_at"] == "2026-12-28T10:00"


def test_store_create_takes_interview_at(tmp_path, monkeypatch):
    store = storage.Store(tmp_path / "data", clock=Clock())
    writes = _record_writes(monkeypatch)
    job = {"id": "Micron:1", "company": "Micron", "title": "Process Engineer"}
    rec = store.create_from_job(job, status="Interview", interview_at="2026-12-28T10:00")
    man = store.create_manual(company="Acme", title="Etch Engineer", status="Interview",
                              interview_at="2026-12-29T09:30")
    assert len(writes) == 2
    for r, iv in ((rec, "2026-12-28T10:00"), (man, "2026-12-29T09:30")):
        on_disk = store.load(r["id"])
        assert on_disk["status_history"] == [
            {"status": "Interview", "at": "2026-12-22T09:00:00", "note": "",
             "interview_at": iv}]
    for kw in ({"status": "Applied", "interview_at": "2026-12-28T10:00"},
               {"status": "Interview", "interview_at": "soon"}):
        with pytest.raises(ValueError, match="interview_at"):
            store.create_from_job({**job, "id": "Micron:2"}, **kw)
        with pytest.raises(ValueError, match="interview_at"):
            store.create_manual(company="Acme", title="Other", **kw)
    assert len(store.list_all()) == 2              # nothing created by the bad calls
    assert len(list((tmp_path / "data" / "applications").iterdir())) == 2


# ---------------------------------------------------------------- storage move check

def _touch(path: Path, data: bytes = b"x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_relative_paths_covers_applications_trash_and_backups(tmp_path):
    root = tmp_path / "data"
    _touch(root / "applications" / "2026-12-22_A_B_1234" / "cv - x.pdf")
    _touch(root / "trash" / "old (2026-12-20)" / "application.json")
    _touch(root / "trash" / "f - files" / "deep" / "note.txt")
    _touch(root / "backups" / "2026.tracker-backup.zip")
    _touch(root / "report.html")
    _touch(root / "unrelated" / "x.txt")
    rels = {Path(p).as_posix() for p in storage.relative_paths(root)}
    assert {"applications", "applications/2026-12-22_A_B_1234",
            "applications/2026-12-22_A_B_1234/cv - x.pdf", "trash", "trash/old (2026-12-20)",
            "trash/old (2026-12-20)/application.json", "trash/f - files/deep/note.txt",
            "backups/2026.tracker-backup.zip"} <= rels
    assert not any(r.startswith(("unrelated", "report")) for r in rels)
    assert storage.relative_paths(tmp_path / "missing") == []


def _make_dir_link(link: Path, target: Path) -> None:
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        os.symlink(target, link, target_is_directory=True)


def test_relative_paths_lists_links_but_does_not_walk_into_them(tmp_path):
    root = tmp_path / "data"
    outside = tmp_path / "outside"
    _touch(outside / "y.txt")
    (root / "trash").mkdir(parents=True)
    _make_dir_link(root / "trash" / "loop", outside)
    rels = {Path(p).as_posix() for p in storage.relative_paths(root)}
    assert "trash/loop" in rels
    assert not any(r.startswith("trash/loop/") for r in rels)


def test_paths_too_long_counts_against_the_new_root(tmp_path):
    src = tmp_path / "data"
    long_name = "f" * 100 + ".pdf"
    _touch(src / "applications" / "app1" / long_name)
    _touch(src / "trash" / "app2" / long_name)
    _touch(src / "applications" / "app3" / "short.pdf")
    short_root = Path("C:/") / "d" if os.name == "nt" else Path("/d")
    assert storage.paths_too_long(short_root, [src]) == []
    storage.check_move_target(short_root, [src])                 # fits: no error
    deep_root = short_root / ("x" * 140)
    found = storage.paths_too_long(deep_root, [src])
    rels = sorted(Path(r).as_posix() for r, _ in found)
    assert rels == ["applications/app1/" + long_name, "trash/app2/" + long_name]
    assert all(n > storage.WIN_MAX_PATH for _, n in found)
    assert found[0][1] == storage.wlen(str(deep_root / found[0][0]))
    with pytest.raises(storage.PathsTooLong) as e:
        storage.check_move_target(deep_root, [src])
    assert e.value.count == 2 and "2 existing paths" in str(e.value)
    assert isinstance(e.value, storage.DataFolderError)


def test_paths_too_long_counts_utf16_units_and_dedupes_sources(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    name = "\U0002070e" * 60 + ".txt"            # 120 UTF-16 units, 60 characters
    for src in (a, b):
        _touch(src / "applications" / "app" / name)
    root = Path("C:/") / ("r" * 120) if os.name == "nt" else Path("/" + "r" * 122)
    found = storage.paths_too_long(root, [a, b])
    assert len(found) == 1                        # the same relative path, counted once
    assert found[0][1] == storage.wlen(str(root / found[0][0])) > storage.WIN_MAX_PATH
    assert len(str(root / found[0][0])) <= storage.WIN_MAX_PATH     # by characters it fits


def test_an_unreadable_folder_fails_the_check(tmp_path, monkeypatch):
    root = tmp_path / "data"
    _touch(root / "applications" / "locked" / "x.pdf")
    real = os.scandir

    def scandir(path):
        if Path(path).name == "locked":
            raise PermissionError("access denied")
        return real(path)
    monkeypatch.setattr(storage.os, "scandir", scandir)
    with pytest.raises(storage.DataFolderError, match="could not read"):
        storage.relative_paths(root)


def _deny_is_dir(monkeypatch, target: Path) -> None:
    real = Path.is_dir

    def is_dir(self, *a, **kw):
        if os.path.normcase(str(self)) == os.path.normcase(str(target)):
            raise PermissionError(13, "Access is denied", str(self))
        return real(self, *a, **kw)
    monkeypatch.setattr(Path, "is_dir", is_dir)


def test_an_unreadable_top_level_folder_fails_the_check(tmp_path, monkeypatch):
    root = tmp_path / "data"
    _touch(root / "applications" / "a" / "x.pdf")
    _deny_is_dir(monkeypatch, root / "applications")
    with pytest.raises(storage.DataFolderError, match="could not read"):
        storage.relative_paths(root)
    with pytest.raises(storage.DataFolderError):
        storage.check_move_target(tmp_path / "new", [root])


# ---------------------------------------------------------------- API move check

def _long_target(tmp_path: Path) -> Path | None:
    """A new data folder whose path is exactly MAX_DATA_FOLDER_LEN (131) units."""
    room = storage.MAX_DATA_FOLDER_LEN - storage.wlen(str(tmp_path)) - len("JobApplications") - 2
    if room < 1:
        return None
    return tmp_path / ("n" * room) / "JobApplications"


def test_settings_refuse_a_new_folder_where_existing_names_are_too_long(make_client, env,
                                                                          tmp_path):
    env.data = tmp_path / "o"                      # a short current data folder
    env.write_settings()
    new = _long_target(tmp_path)
    old_len = storage.wlen(str(env.data))
    rel_len = storage.WIN_MAX_PATH - old_len - 1   # longest name that still fits under old
    if new is None or rel_len <= storage.WIN_MAX_PATH - storage.wlen(str(new)) - 1:
        pytest.skip("tmp_path is too long to build the case")
    client = make_client()
    create(client)
    prefix = "applications\\handmade\\" if os.name == "nt" else "applications/handmade/"
    _touch(env.data / (prefix + "f" * (rel_len - len(prefix))))
    new.parent.mkdir(parents=True)
    before = (env.home / st.SETTINGS_FILE).read_text(encoding="utf-8")
    r = client.put("/api/settings", json={"data_folder": str(new)})
    assert r.status_code == 400, r.text
    body = r.json()
    assert body["code"] == "paths_too_long" and body["count"] == 1
    assert body["longest"] > storage.WIN_MAX_PATH
    assert "1 existing path " in body["error"] and "shorter path" in body["error"]
    assert (env.home / st.SETTINGS_FILE).read_text(encoding="utf-8") == before
    assert not new.exists()                        # nothing created at the new place
    assert client.get("/api/settings").json()["settings"]["data_folder"] == str(env.data.resolve())
    assert len(client.get("/api/applications").json()["applications"]) == 1
    # A folder no longer than the current one is fine.
    other = tmp_path / "q"
    other.mkdir()
    r = client.put("/api/settings", json={"data_folder": str(other)})
    assert r.status_code == 200, r.text


def test_settings_check_a_folder_that_was_already_moved_by_hand(make_client, env, tmp_path,
                                                                monkeypatch):
    client = make_client()
    app_id = create(client)["application"]["id"]
    new = tmp_path / "Moved" / "JobApplications"
    new.parent.mkdir()
    shutil.move(str(env.data), str(new))
    # Pretend Windows' limit is just short of the moved folder's longest path.
    longest = max(storage.wlen(str(new / r)) for r in storage.relative_paths(new))
    monkeypatch.setattr(storage, "WIN_MAX_PATH", longest - 1)
    r = client.put("/api/settings", json={"data_folder": str(new)})
    assert r.status_code == 400 and r.json()["code"] == "paths_too_long", r.text
    monkeypatch.undo()                             # the real limit: everything fits
    r = client.put("/api/settings", json={"data_folder": str(new)})
    assert r.status_code == 200, r.text
    apps = client.get("/api/applications").json()["applications"]
    assert [a["id"] for a in apps] == [app_id]     # the moved records are picked up
    assert Path(saved_settings(env)["data_folder"]) == new.resolve()


@pytest.mark.parametrize("deny", ["old_root", "old_applications"])
def test_settings_refuse_when_the_names_cannot_be_checked(client, env, tmp_path, monkeypatch,
                                                          deny):
    create(client)
    new = tmp_path / "Elsewhere" / "JobApplications"
    new.parent.mkdir()
    before = (env.home / st.SETTINGS_FILE).read_text(encoding="utf-8")
    _deny_is_dir(monkeypatch, env.data.resolve() if deny == "old_root"
                 else env.data.resolve() / "applications")
    r = client.put("/api/settings", json={"data_folder": str(new)})
    monkeypatch.undo()
    assert r.status_code == 400, r.text
    assert r.json()["code"] == "invalid" and "not changed" in r.json()["error"]
    assert (env.home / st.SETTINGS_FILE).read_text(encoding="utf-8") == before
    assert not new.exists()
    assert len(client.get("/api/applications").json()["applications"]) == 1


def test_settings_without_a_folder_change_skip_the_check(client, env, monkeypatch):
    create(client)
    calls = []
    monkeypatch.setattr(storage, "check_move_target", lambda *a: calls.append(a))
    r = client.put("/api/settings", json={"data_folder": str(env.data), "stale_days": 9})
    assert r.status_code == 200 and calls == []
    assert client.put("/api/settings", json={"stale_days": 8}).status_code == 200 and calls == []


def test_first_run_checks_an_existing_data_folder(make_client, env, tmp_path, monkeypatch):
    seeded = tmp_path / "Second PC" / "JobApplications"
    _touch(seeded / "applications" / "a" / ("f" * 50 + ".pdf"))
    (env.home / st.SETTINGS_FILE).unlink()
    c = make_client()
    assert c.get("/api/setup-state").json()["needs_setup"] is True
    monkeypatch.setattr(storage, "WIN_MAX_PATH", storage.wlen(str(seeded)) + 20)
    r = c.post("/api/settings", json={"data_folder": str(seeded), "jobs_data_dir": str(env.jobs_dir)})
    assert r.status_code == 400 and r.json()["code"] == "paths_too_long"
    assert not (env.home / st.SETTINGS_FILE).exists()


# ---------------------------------------------------------------- launchers

def test_launchers_exist_and_use_the_venv():
    bat = BAT.read_text(encoding="utf-8")
    cmd = COMMAND.read_bytes().decode("utf-8")
    assert ".venv\\Scripts\\python.exe" in bat and "-m apptracker %*" in bat
    assert ".venv/bin/python" in cmd and '-m apptracker "$@"' in cmd
    for text in (bat, cmd):
        assert "pip install -r requirements.txt -r requirements-tracker.txt" in text
        assert "import fastapi, uvicorn" in text
        assert "3, 11" in text
    assert bat.count("pause") >= 4                 # every error path waits
    assert cmd.count("fail ") >= 4 and "read -r -p" in cmd


def test_bat_has_no_labels_so_lf_endings_are_safe():
    # .gitattributes checks .bat out with CRLF; the launcher still has no labels
    # or goto, which cmd.exe mis-parses if it is ever saved with LF endings.
    lines = [line for line in BAT.read_text(encoding="utf-8").splitlines()
             if not line.lower().startswith("rem ")]
    assert not any(line.lstrip().startswith(":") for line in lines)
    assert not any("goto" in line.lower() or "call :" in line.lower() for line in lines)
    for line in lines:                             # echo inside ( ) blocks: no bare ")"
        if line.strip().lower().startswith("echo") and line.startswith("  "):
            assert ")" not in line and "(" not in line, line


def test_line_endings_attributes():
    attrs = (REPO / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert "*.bat text eol=crlf" in attrs and "*.cmd text eol=crlf" in attrs
    raw = BAT.read_bytes()
    lf_only = raw.count(b"\n") - raw.count(b"\r\n")
    assert lf_only == 0 or raw.count(b"\r\n") == 0      # CRLF or LF, never mixed
    git = shutil.which("git")
    if git is None:
        pytest.skip("no git")
    inside = subprocess.run([git, "rev-parse", "--is-inside-work-tree"], cwd=REPO,
                            capture_output=True, text=True)
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        pytest.skip("not a git checkout")
    r = subprocess.run([git, "check-attr", "eol", "--", BAT.name, COMMAND.name], cwd=REPO,
                       capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        pytest.skip("git check-attr gave no answer")
    assert f"{BAT.name}: eol: crlf" in r.stdout and f"{COMMAND.name}: eol: lf" in r.stdout


def test_command_file_is_lf_bash_and_parses():
    raw = COMMAND.read_bytes()
    assert b"\r" not in raw and raw.startswith(b"#!/bin/bash\n")
    if os.name == "nt":
        # "bash" on Windows may be the WSL launcher with no distro installed;
        # the syntax check runs on Linux/macOS (CI).
        return
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")
    r = subprocess.run([bash, "-n", str(COMMAND)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


@pytest.mark.skipif(os.name != "nt", reason="Windows launcher")
def test_bat_reports_missing_requirements_and_waits(tmp_path):
    """A copy of the launcher next to a fake venv Python that lacks the packages."""
    folder = tmp_path / "Repo with spaces"
    folder.mkdir()
    shutil.copy(BAT, folder / BAT.name)
    # A fresh empty venv: Python itself, none of the tracker requirements.
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(folder / ".venv")],
                   check=True, timeout=120)
    scripts = folder / ".venv" / "Scripts"
    envv = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    probe = subprocess.run([str(scripts / "python.exe"), "-c", "import fastapi"],
                           capture_output=True, env=envv)
    if probe.returncode == 0:
        pytest.skip("the base Python has the tracker requirements installed")
    proc = subprocess.Popen(["cmd", "/c", str(folder / BAT.name)], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=envv,
                            cwd=str(tmp_path))
    chunks: list[bytes] = []
    reader = threading.Thread(target=lambda: chunks.extend(iter(proc.stdout.readline, b"")),
                              daemon=True)
    reader.start()
    try:
        deadline = time.monotonic() + 90
        while b"requirements are missing" not in b"".join(chunks):
            assert proc.poll() is None, b"".join(chunks).decode(errors="replace")
            assert time.monotonic() < deadline, "no requirements message"
            time.sleep(0.1)
        time.sleep(1.5)
        # Still running with stdin open and nothing typed: the window waits
        # (pause), whatever language its prompt is in.
        assert proc.poll() is None, "the launcher did not wait for a key"
        proc.stdin.write(b"\r\n")
        proc.stdin.close()
        assert proc.wait(timeout=30) == 1
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=30)
    reader.join(timeout=10)
    out = b"".join(chunks).decode(errors="replace")
    assert "pip install -r requirements.txt -r requirements-tracker.txt" in out


# ---------------------------------------------------------------- README

def _section(text: str, heading: str) -> str:
    start = text.index(heading)
    nxt = text.find("\n## ", start + len(heading))
    return text[start: nxt if nxt != -1 else len(text)]


def test_readme_tracker_section_covers_using_it():
    text = README.read_text(encoding="utf-8")
    sec = _section(text, "\n## Tracker")
    for needle in ("requirements-tracker.txt", "Start Tracker.bat", "Start Tracker.command",
                   "chmod +x", "python -m apptracker", "First run", "Needs attention",
                   "My applications", "Back up now", "backups", ".ics", "CSV", "report.html",
                   "OneDrive", "Moving the data folder", "Export my marks", "Import marks",
                   "Quit", "Documents/JobApplications", "never"):
        assert needle in sec, needle
    assert sec.index("Start Tracker.bat") < sec.index("### Design notes")
    move = _section(sec, "### Moving the data folder")
    assert "Quit" in move and "Settings" in move
    site = _section(text, "\n## The site")
    assert "Export my marks" in site and "no network request" in site
    assert "127.0.0.1" in site or "locally" in site


def test_readme_holds_no_personal_paths():
    text = README.read_text(encoding="utf-8")
    assert "C:\\Users\\" not in text and "/Users/" not in text
    assert not re.search(r"[\w.+-]+@[\w-]+\.[a-z]{2,}", _section(text, "\n## Tracker"))
