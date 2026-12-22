"""Tracker settings: one JSON file in the platformdirs user data dir.

Never in the repo and never in the data folder, so the data folder can be
synced (OneDrive/Dropbox) without the index or settings in it.

    Windows: %LOCALAPPDATA%\\apptracker\\settings.json
    macOS:   ~/Library/Application Support/apptracker/settings.json

The directory can be overridden with the APPTRACKER_HOME environment variable
(tests, a portable setup). Every function also takes an explicit path.
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path
from typing import Any

from apptracker.storage import (REPO_ROOT, STATUSES, DataFolderError, TrackerError,
                                atomic_write_json, check_data_folder)

log = logging.getLogger(__name__)

APP_NAME = "apptracker"
SETTINGS_FILE = "settings.json"
INDEX_FILE = "index.sqlite3"
DATA_FOLDER_NAME = "JobApplications"
PAGES_URL = "https://nguyendangdrexel.github.io/semi-jobs/"
DEFAULT_STALE_DAYS = 21
ENV_HOME = "APPTRACKER_HOME"
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class SettingsError(TrackerError):
    """A setting value is not acceptable."""


def app_dir() -> Path:
    """The tracker's own folder (settings + search index)."""
    env = os.environ.get(ENV_HOME, "").strip()
    if env:
        return Path(env)
    import platformdirs
    return Path(platformdirs.user_data_dir(APP_NAME, appauthor=False, roaming=False))


def settings_path(home: Path | None = None) -> Path:
    return (home or app_dir()) / SETTINGS_FILE


def index_path(home: Path | None = None) -> Path:
    return (home or app_dir()) / INDEX_FILE


def default_data_folder() -> Path:
    """<Documents>/JobApplications. On Windows this follows a Documents folder
    moved into OneDrive (and its localized name, e.g. 'Tài liệu')."""
    import platformdirs
    return Path(platformdirs.user_documents_dir()) / DATA_FOLDER_NAME


def main_checkout_root(repo_root: Path = REPO_ROOT) -> Path:
    """The main checkout when running from a linked git worktree, else repo_root.

    A worktree's .git is a file 'gitdir: <main>/.git/worktrees/<name>'.
    Read only; never writes anything there.
    """
    git = repo_root / ".git"
    try:
        if git.is_file():
            text = git.read_text(encoding="utf-8", errors="replace").strip()
            if text.startswith("gitdir:"):
                gitdir = Path(text.split(":", 1)[1].strip())
                if not gitdir.is_absolute():
                    gitdir = (repo_root / gitdir).resolve()
                if gitdir.parent.name == "worktrees" and gitdir.parents[1].name == ".git":
                    main = gitdir.parents[2]
                    if (main / "site").is_dir():
                        return main
    except OSError:
        pass
    return repo_root


@dataclass
class Settings:
    data_folder: str = ""
    pages_url: str = PAGES_URL
    statuses: list[str] = field(default_factory=lambda: list(STATUSES))
    stale_days: int = DEFAULT_STALE_DAYS
    cv_names: dict[str, str] = field(default_factory=dict)
    # Where jobs.json / closed.json are read; empty = the main checkout's site/data.
    jobs_data_dir: str = ""
    # Unknown keys from the file are kept so newer versions don't lose settings.
    extra: dict[str, Any] = field(default_factory=dict)

    def to_json(self) -> dict:
        out = asdict(self)
        extra = out.pop("extra")
        return {**extra, **out}

    def jobs_dir(self) -> Path:
        if self.jobs_data_dir:
            return Path(self.jobs_data_dir)
        return main_checkout_root() / "site" / "data"


def defaults() -> Settings:
    return Settings(data_folder=str(default_data_folder()))


def validate(s: Settings, *, repo_root: Path | None = None) -> Settings:
    """Raise SettingsError for a bad value; returns a cleaned copy."""
    try:
        folder = str(check_data_folder(s.data_folder, repo_root=repo_root))
    except DataFolderError as e:
        raise SettingsError(str(e)) from None

    url = (s.pages_url or "").strip()
    if url:
        if not re.match(r"^https://[^\s/]+\.[^\s/]+(/\S*)?$", url):
            raise SettingsError("Pages URL must be an https:// address")
        if not url.endswith("/"):
            url += "/"

    if not isinstance(s.statuses, list) or not s.statuses:
        raise SettingsError("statuses must be a non-empty list")
    statuses = []
    for st in s.statuses:
        if not isinstance(st, str) or not st.strip() or len(st.strip()) > 40:
            raise SettingsError(f"bad status name {st!r}")
        if st.strip() in statuses:
            raise SettingsError(f"duplicate status {st.strip()!r}")
        statuses.append(st.strip())
    for needed in ("Saved", "Applied"):
        if needed not in statuses:
            raise SettingsError(f"statuses must include {needed!r}")

    if isinstance(s.stale_days, bool) or not isinstance(s.stale_days, int) \
            or not 1 <= s.stale_days <= 365:
        raise SettingsError("stale_days must be a whole number from 1 to 365")

    if not isinstance(s.cv_names, dict):
        raise SettingsError("cv_names must be an object")
    names = {}
    for sha, name in s.cv_names.items():
        if not isinstance(sha, str) or not _SHA_RE.match(sha.lower()):
            raise SettingsError(f"cv_names key is not a SHA-256: {sha!r}")
        if not isinstance(name, str) or len(name) > 100:
            raise SettingsError("CV name must be text of at most 100 characters")
        if name.strip():
            names[sha.lower()] = name.strip()

    jobs_dir = (s.jobs_data_dir or "").strip()
    if jobs_dir and not Path(jobs_dir).is_absolute():
        raise SettingsError("jobs_data_dir must be an absolute path")

    return Settings(data_folder=folder, pages_url=url, statuses=statuses,
                    stale_days=s.stale_days, cv_names=names, jobs_data_dir=jobs_dir,
                    extra=dict(s.extra or {}))


def from_json(data: Any) -> Settings:
    if not isinstance(data, dict):
        raise SettingsError("settings file is not a JSON object")
    known = {f.name for f in fields(Settings)} - {"extra"}
    s = defaults()
    for k in known:
        if k in data:
            setattr(s, k, data[k])
    s.extra = {k: v for k, v in data.items() if k not in known and k != "extra"}
    return s


def exists(path: Path | None = None) -> bool:
    """False on first run (the UI then asks for the data folder)."""
    return (path or settings_path()).is_file()


def load(path: Path | None = None) -> Settings:
    """Settings from disk; defaults when missing.

    A file that is not valid JSON is renamed to settings.json.corrupt-<time>
    (kept for the user) and defaults are returned, so the tracker still starts.
    Values are not validated here; call validate() before using them.
    """
    path = path or settings_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return defaults()
    try:
        return from_json(json.loads(raw))
    except (ValueError, SettingsError) as e:
        bad = path.with_name(f"{path.name}.corrupt-{datetime.now():%Y%m%d-%H%M%S}")
        log.warning("settings file unreadable (%s); moved to %s", e, bad.name)
        try:
            os.replace(path, bad)
        except OSError:
            pass
        return defaults()


def save(s: Settings, path: Path | None = None, *, repo_root: Path | None = None) -> Settings:
    """Validate and write atomically. Returns the cleaned settings."""
    clean = validate(s, repo_root=repo_root)
    atomic_write_json(path or settings_path(), clean.to_json())
    return clean
