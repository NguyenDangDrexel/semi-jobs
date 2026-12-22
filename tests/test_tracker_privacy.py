"""Personal tracker data must never be in the public repo (TRACKER_SPEC 2, 8, 12 Privacy).

- no tracked file is an application.json, a saved JD or a CV copy, or lives
  under a JobApplications/ (or apptracker-data/) folder;
- nothing published under site/data/ contains tracker record fields;
- .gitignore covers the local data folder names;
- a data folder inside the repo, its worktree or the main checkout is refused.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path, PurePosixPath

import pytest

from apptracker import settings as st
from apptracker import storage
from apptracker.storage import DataFolderError, Store

REPO = storage.REPO_ROOT
DATA_DIR_NAMES = {"jobapplications", "apptracker-data"}
RECORD_MARKERS = ('"status_history"', '"job_snapshot"', '"date_applied"')


def tracked_files() -> list[str]:
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    res = subprocess.run(["git", "-c", "core.quotepath=off", "ls-files", "-z"], cwd=REPO,
                         capture_output=True)
    if res.returncode != 0:
        pytest.skip("not a git checkout")
    return [p for p in res.stdout.decode("utf-8", errors="replace").split("\0") if p]


def test_no_tracker_data_files_are_tracked():
    files = tracked_files()
    assert files, "git ls-files returned nothing"
    bad = []
    for f in files:
        p = PurePosixPath(f)
        name = p.name.casefold()
        parts = {part.casefold() for part in p.parts[:-1]}
        if name == storage.RECORD_FILE or parts & DATA_DIR_NAMES:
            bad.append(f)
        elif name in (storage.JD_MD, storage.JD_HTML) or name.startswith(
                tuple(v.casefold() for v in storage.KIND_PREFIX.values())):
            bad.append(f)
        elif name.endswith((".tracker-backup.zip", ".sqlite3")) or name == st.SETTINGS_FILE:
            bad.append(f)
    assert bad == [], f"tracker data is tracked by git: {bad}"


def test_published_site_data_has_no_tracker_records():
    bad = []
    for f in tracked_files():
        if not f.startswith("site/data/"):
            continue
        text = (REPO / f).read_text(encoding="utf-8", errors="replace")
        if any(m in text for m in RECORD_MARKERS):
            bad.append(f)
    assert bad == [], f"tracker fields found in published data: {bad}"


def test_gitignore_covers_local_data():
    lines = {line.strip() for line in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()}
    assert "JobApplications/" in lines
    assert "apptracker-data/" in lines


@pytest.mark.parametrize("sub", ["", "JobApplications", "site/data/JobApplications",
                                 "state", "a/b/c/../JobApplications", "apptracker"])
def test_data_folder_inside_repo_refused(sub, tmp_path):
    target = REPO / sub if sub else REPO
    with pytest.raises(DataFolderError):
        storage.check_data_folder(target)
    with pytest.raises(DataFolderError):
        Store(target)
    with pytest.raises(st.SettingsError):
        st.save(st.Settings(data_folder=str(target)), tmp_path / "settings.json")
    assert not (tmp_path / "settings.json").exists()


def test_data_folder_inside_main_checkout_refused():
    main = st.main_checkout_root()
    with pytest.raises(DataFolderError):
        storage.check_data_folder(main / "JobApplications")


def test_refusal_creates_nothing_in_repo():
    target = REPO / "JobApplications"
    existed = target.exists()
    with pytest.raises(DataFolderError):
        Store(target)
    assert target.exists() == existed


def test_default_locations_are_outside_repo():
    assert not storage._is_within(st.default_data_folder().resolve(), REPO)
    assert not storage._is_within(st.app_dir().resolve(), REPO)
    storage.check_data_folder(st.default_data_folder())


def test_data_folder_containing_repo_refused():
    for target in (REPO.parent, st.main_checkout_root().parent):
        with pytest.raises(DataFolderError, match="contain the repo"):
            storage.check_data_folder(target)


def test_tests_never_use_the_real_user_data_dir(tmp_path):
    """conftest.py points APPTRACKER_HOME at a temp folder for every test."""
    home = Path(os.environ["APPTRACKER_HOME"])
    assert home == tmp_path / "apptracker-home"
    assert st.settings_path().parent == home and st.index_path().parent == home
