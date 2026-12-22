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

from apptracker.storage import (STATUSES, DataFolderError, TrackerError, atomic_write_json,
                                check_data_folder, main_checkout_root)

log = logging.getLogger(__name__)

APP_NAME = "apptracker"
SETTINGS_FILE = "settings.json"
INDEX_FILE = "index.sqlite3"
DATA_FOLDER_NAME = "JobApplications"
PAGES_URL = "https://nguyendangdrexel.github.io/semi-jobs/"
DEFAULT_STALE_DAYS = 21
ENV_HOME = "APPTRACKER_HOME"
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
MAX_STATUSES = 50                 # same limits as the page's parseStatuses (tracker.js)
STATUS_MAX_LEN = 40
PAGES_URL_MAX_LEN = 2000
# A DNS name: dot-separated labels of letters, digits and inner hyphens (IDNs as xn--).
_HOST_RE = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
                      r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
_URL_PATH_RE = re.compile(r"^[A-Za-z0-9._~%/-]*$")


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
    """<Documents>/JobApplications, using the OS's own Documents folder (so a
    Documents folder that was moved, synced or has a localized name is followed)."""
    import platformdirs
    return Path(platformdirs.user_documents_dir()) / DATA_FOLDER_NAME


@dataclass
class Settings:
    data_folder: str = ""
    pages_url: str = PAGES_URL
    statuses: list[str] = field(default_factory=lambda: list(STATUSES))
    stale_days: int = DEFAULT_STALE_DAYS
    cv_names: dict[str, str] = field(default_factory=dict)
    # Where jobs.json / closed.json are read; empty = the main checkout's site/data.
    jobs_data_dir: str = ""
    # The data folder the tracker has set up (created or opened). If it is the
    # configured folder and has gone missing, the tracker reports it instead of
    # creating a new empty folder there.
    data_folder_ready: str = ""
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


def clean_pages_url(value: Any) -> str:
    """The published-site URL, normalised; "" when empty. One rule, shared with
    the page's pagesUrl/pagesDataUrl (site/tracker.js), which must accept
    exactly the same set and give the same result:

    1. Trim; empty (or only whitespace) means "not set".
    2. Refused anywhere: more than 2000 characters, a backslash, whitespace,
       a control character (U+0000-U+001F, U+007F), "?" or "#".
    3. Starts with "https://" (any letter case). The rest splits at the first
       "/" into authority and path (no "/" -> path "/").
    4. Authority: no "@"; "host" or "host:digits" (empty digits = no port).
    5. Host: lower-cased, trailing dots removed, then 2+ dot-separated labels
       of a-z 0-9 "-", each 1-63 characters, not starting or ending with "-",
       253 characters at most. The last label is not all digits and not "0x"
       + hex digits, so no IPv4 address in any notation (1.2.3.4, 0x7f.1).
    6. Port: 1-65535 (0 and larger refused); 443 is dropped.
    7. Path: "/" followed only by A-Z a-z 0-9 . _ ~ % / -; a "/" is added at
       the end when missing.
    Result: "https://" + host + (":" + port unless none or 443) + path.
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        raise SettingsError("Pages URL must be text")
    url = value.strip()
    if not url:
        return ""
    bad = "Pages URL must be a plain https:// address, like " + PAGES_URL
    if len(url) > PAGES_URL_MAX_LEN or "\\" in url or _CTRL_RE.search(url) \
            or any(ch.isspace() for ch in url):
        raise SettingsError(bad)
    if "?" in url or "#" in url:
        raise SettingsError("Pages URL cannot have a query (?) or fragment (#)")
    if url[:8].lower() != "https://":
        raise SettingsError("Pages URL must be an https:// address")
    authority, slash, path = url[8:].partition("/")
    path = "/" + path if slash else "/"
    if "@" in authority:
        raise SettingsError("Pages URL cannot contain a user name or password")
    m = re.fullmatch(r"([^:]*)(?::([0-9]*))?", authority)
    if not m:
        raise SettingsError(bad)
    host = m.group(1).lower().rstrip(".")
    if not host.isascii() or not _HOST_RE.match(host):
        raise SettingsError(bad)
    last = host.rsplit(".", 1)[-1]
    if last.isdigit() or re.fullmatch(r"0x[0-9a-f]*", last):
        raise SettingsError("Pages URL must use a host name, not an IP address")
    port = int(m.group(2)) if m.group(2) else None
    if port is not None and not 1 <= port <= 65535:
        raise SettingsError(bad)
    if not _URL_PATH_RE.match(path):
        raise SettingsError(bad)
    if not path.endswith("/"):
        path += "/"
    netloc = host if port in (None, 443) else f"{host}:{port}"
    return f"https://{netloc}{path}"


def pages_origin(value: Any) -> str | None:
    """https://host[:port] of a Pages URL that passes clean_pages_url, else None."""
    try:
        url = clean_pages_url(value)
    except SettingsError:
        return None
    if not url:
        return None
    return url[:url.index("/", len("https://"))]


def validate(s: Settings, *, repo_root: Path | None = None) -> Settings:
    """Raise SettingsError for a bad value; returns a cleaned copy."""
    try:
        folder = str(check_data_folder(s.data_folder, repo_root=repo_root))
    except DataFolderError as e:
        raise SettingsError(str(e)) from None

    url = clean_pages_url(s.pages_url)

    if not isinstance(s.statuses, list) or not s.statuses:
        raise SettingsError("statuses must be a non-empty list")
    if len(s.statuses) > MAX_STATUSES:
        raise SettingsError(f"at most {MAX_STATUSES} statuses")
    statuses = []
    for st in s.statuses:
        if not isinstance(st, str) or not st.strip() or len(st.strip()) > STATUS_MAX_LEN:
            raise SettingsError(f"bad status name {st!r}")
        if _CTRL_RE.search(st.strip()):
            raise SettingsError("status names cannot hold control characters")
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

    ready = s.data_folder_ready if isinstance(s.data_folder_ready, str) else ""
    if ready and not Path(ready).is_absolute():
        ready = ""

    return Settings(data_folder=folder, pages_url=url, statuses=statuses,
                    stale_days=s.stale_days, cv_names=names, jobs_data_dir=jobs_dir,
                    data_folder_ready=ready, extra=dict(s.extra or {}))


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
        raw = path.read_text(encoding="utf-8-sig")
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
