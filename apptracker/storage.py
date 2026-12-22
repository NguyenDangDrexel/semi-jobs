"""Application folders: the tracker's source of truth (TRACKER_SPEC section 6).

Layout of the data folder (outside the repo, may sit in OneDrive/Dropbox):

    JobApplications/
      applications/<date>_<company>_<title>_<4char>/
        application.json
        job_description.md       saved JD (Markdown)
        job_description.html     original HTML from the feed, if fetched
        cv - <original name>     exact copy of the submitted CV
        cover letter - <name>    optional extra files
      trash/                     deleted application folders
      backups/

Rules kept here:
- every write is atomic (temp file in the same folder, then os.replace);
- uploaded files are copied, never moved; their originals are never changed;
- uploads are limited to 20 MB, an extension allow-list and a magic-byte check;
- a file is only ever resolved inside its own application folder;
- a data folder inside a git checkout (this repo, its worktrees) is refused.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import logging
import os
import re
import tempfile
import threading
import time
import unicodedata
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, Callable, Iterable

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
REPO_ROOT = Path(__file__).resolve().parents[1]

STATUSES = ("Saved", "Applied", "Assessment", "Interview", "Offer", "Rejected",
            "Withdrawn", "No response")
SOURCES = ("scraped", "manual")
FILE_KINDS = ("cv", "cover_letter", "other")
KIND_PREFIX = {"cv": "cv - ", "cover_letter": "cover letter - ", "other": "file - "}
_NOT_APPLIED = ("Saved", "Withdrawn")     # statuses that do not imply an application
SNAPSHOT_FIELDS = ("company", "title", "location", "url", "posted", "category", "tags", "type")
EDITABLE_FIELDS = ("contact", "follow_up", "notes", "date_applied", "snooze_until",
                   "posting_closed_on", "job_snapshot")

APPLICATIONS = "applications"
TRASH = "trash"
BACKUPS = "backups"
RECORD_FILE = "application.json"
JD_MD = "job_description.md"
JD_HTML = "job_description.html"
RESERVED_FILES = {RECORD_FILE.casefold(), JD_MD.casefold(), JD_HTML.casefold()}

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
ALLOWED_EXTENSIONS = (".pdf", ".docx", ".doc", ".rtf", ".odt", ".txt", ".md")
SNIFF_BYTES = 2048
FOLDER_NAME_MAX = 60
FILE_NAME_MAX = 100
FILE_NAME_MAX_BYTES = 200           # UTF-8 bytes; macOS/APFS allows 255 per name
TRASH_NAME_MAX = 80                 # trash/<folder name + time stamp>

# Windows paths are limited to 260 characters (259 usable) unless long paths
# are enabled machine-wide, which can't be assumed; the data folder may also
# be opened on a Windows PC later through OneDrive. The longest path the
# tracker creates is <root>\trash\<TRASH_NAME_MAX>\<file name>, so the data
# folder's own path must leave room for that with a file name of at least
# MIN_FILE_NAME characters. File names are shortened to the room left.
# Windows counts UTF-16 code units: a character outside the BMP ("\U0002070e",
# most emoji) counts 2, so every path length here is measured with wlen().
WIN_MAX_PATH = 259
MIN_FILE_NAME = 40
_REL_DIR_MAX = max(len(APPLICATIONS) + FOLDER_NAME_MAX, len(TRASH) + TRASH_NAME_MAX) + 3
MAX_DATA_FOLDER_LEN = WIN_MAX_PATH - _REL_DIR_MAX - MIN_FILE_NAME

_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                 *(f"COM{i}" for i in range(10)), *(f"LPT{i}" for i in range(10)),
                 "COM¹", "COM²", "COM³", "LPT¹", "LPT²", "LPT³"}
_WIN_FORBIDDEN = set('<>:"/\\|?*')
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP_MAGIC = b"PK\x03\x04"


class TrackerError(Exception):
    """Base class for errors the API turns into a 4xx response."""


class DataFolderError(TrackerError):
    """The data folder is not acceptable (e.g. inside the git repo)."""


class NotFound(TrackerError):
    """No such application or file."""


class DuplicateApplication(TrackerError):
    """A record for this job_id already exists. `.app_id` is the existing one."""

    def __init__(self, job_id: str, app_id: str):
        super().__init__(f"job {job_id!r} is already tracked")
        self.job_id = job_id
        self.app_id = app_id


class UploadRejected(TrackerError):
    """File too big, wrong extension, or bytes that do not match the extension."""


class FileInUse(TrackerError):
    """A move was refused because another program holds a file open. Nothing changed."""

    def __init__(self, message: str = "a file in this application is open in another "
                                      "program; close it and try again"):
        super().__init__(message)


# ---------------------------------------------------------------- time helpers

def now_local() -> datetime:
    return datetime.now().replace(microsecond=0)


def iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def parse_day(value: Any) -> date | None:
    """'YYYY-MM-DD' (or an ISO date-time) -> date; anything else -> None."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def parse_datetime(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _check_day(name: str, value: Any) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str) and _DATE_RE.match(value) and parse_day(value):
        return value
    raise ValueError(f"{name} must be YYYY-MM-DD or null")


def _check_datetime(name: str, value: Any) -> str | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return iso(value)
    if isinstance(value, str) and len(value) >= 16 and parse_datetime(value):
        return value
    raise ValueError(f"{name} must be an ISO date-time (YYYY-MM-DDTHH:MM) or null")


# ---------------------------------------------------------------- data folder checks

def _git_marker(folder: Path) -> Path | None:
    """The first ancestor (or the folder itself) that contains a .git entry."""
    for p in (folder, *folder.parents):
        try:
            if (p / ".git").exists():
                return p
        except OSError:
            continue
    return None


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def main_checkout_root(repo_root: Path = REPO_ROOT) -> Path:
    """The main checkout when running from a linked git worktree, else repo_root.

    A worktree's .git is a file 'gitdir: <main>/.git/worktrees/<name>'.
    Read only; never writes anything there.
    """
    git = repo_root / ".git"
    try:
        if git.is_file():
            text = git.read_text(encoding="utf-8-sig", errors="replace").strip()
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


def check_data_folder(path: str | os.PathLike, *, repo_root: Path | None = None) -> Path:
    """Return the resolved data folder, or raise DataFolderError.

    Refused, so personal data can never be committed or zipped up with code:
    - relative paths;
    - this repo, its main checkout (when run from a worktree), any folder
      inside them, and any folder that contains them (e.g. their parent:
      backups would zip the repo and its .venv);
    - any folder inside a git checkout (a .git in it or any ancestor);
    - a path longer than MAX_DATA_FOLDER_LEN characters as Windows counts
      them (UTF-16 units, see wlen; Windows 260-character path limit, see
      WIN_MAX_PATH).
    """
    if path is None or not str(path).strip():
        raise DataFolderError("no data folder set")
    p = Path(os.path.expanduser(str(path).strip()))
    if not p.is_absolute():
        raise DataFolderError(f"data folder must be an absolute path: {p}")
    p = p.resolve()
    root = (repo_root or REPO_ROOT).resolve()
    for code_root in dict.fromkeys((root, main_checkout_root(root).resolve())):
        if _is_within(p, code_root):
            raise DataFolderError(f"data folder may not be inside the repo ({code_root}): {p}")
        if _is_within(code_root, p):
            raise DataFolderError(
                f"data folder may not contain the repo ({code_root}); choose a folder "
                f"outside it: {p}")
    if wlen(str(p)) > MAX_DATA_FOLDER_LEN:
        raise DataFolderError(
            f"data folder path is {wlen(str(p))} characters; Windows limits a full path to "
            f"{WIN_MAX_PATH + 1} characters and the tracker needs up to "
            f"{WIN_MAX_PATH - MAX_DATA_FOLDER_LEN} characters inside the folder, so choose "
            f"a folder whose path is at most {MAX_DATA_FOLDER_LEN} characters: {p}")
    marker = _git_marker(p)
    if marker is not None:
        raise DataFolderError(
            f"data folder may not be inside a git checkout ({marker}): {p}")
    if p.exists() and not p.is_dir():
        raise DataFolderError(f"data folder is a file: {p}")
    return p


class DataFolderMissing(DataFolderError):
    """A data folder that was set up before is gone (or lost its applications/)."""


def missing_folder_message(root: Path, what: str = "") -> str:
    return (f"The data folder {root} is missing{what}. If you moved or renamed it, choose its "
            f"new location in Settings.")


def check_layout(root: str | os.PathLike) -> None:
    """Raise DataFolderMissing unless root and root/applications are folders.

    Other errors (e.g. access denied) raise DataFolderError; nothing is created."""
    root = Path(root)
    try:
        if not root.is_dir():
            raise DataFolderMissing(missing_folder_message(root))
        if not (root / APPLICATIONS).is_dir():
            raise DataFolderMissing(missing_folder_message(
                root, f" its {APPLICATIONS} folder"))
    except OSError as e:
        raise DataFolderError(f"could not read the data folder {root}: {e}") from None


def create_layout(root: str | os.PathLike) -> list[Path]:
    """Make root (its parent must exist) and applications/, trash/, backups/.

    Returns the folders this call created, in order. If one cannot be made,
    the ones made so far are removed again (remove_created) and the error is
    raised, so a failure leaves nothing behind."""
    root = Path(root)
    created: list[Path] = []
    try:
        for d in (root, root / APPLICATIONS, root / TRASH, root / BACKUPS):
            try:
                d.mkdir()
            except FileExistsError:
                if not d.is_dir():
                    raise
            else:
                created.append(d)
    except BaseException:
        remove_created(created)
        raise
    return created


def remove_created(dirs: Iterable[Path]) -> None:
    """Remove folders made by create_layout, newest first, only while empty
    (os.rmdir; never a recursive delete). Folders that are not empty stay."""
    for d in reversed(list(dirs)):
        try:
            os.rmdir(d)
        except OSError as e:
            log.warning("left %s in place: %s", d, e)


class PathsTooLong(DataFolderError):
    """Existing names would exceed the Windows path limit under a new data folder.

    `.count` paths are too long; `.longest` is (relative path, full length).
    """

    def __init__(self, new_root: Path, too_long: list[tuple[str, int]]):
        self.count = len(too_long)
        self.longest = too_long[0]
        rel, units = self.longest
        super().__init__(
            f"cannot use {new_root}: {self.count} existing "
            f"{'path' if self.count == 1 else 'paths'} in the data folder would be longer "
            f"than Windows allows ({WIN_MAX_PATH + 1} characters) there; the longest would "
            f"be {units} characters ({rel}). Choose a folder with a shorter path, or "
            f"shorten those folder and file names first.")


MOVE_CHECK_DIRS = (APPLICATIONS, TRASH, BACKUPS)


def _entry_is_link(entry: os.DirEntry) -> bool:
    """A symlink or a Windows directory junction: listed, never walked into."""
    if entry.is_symlink():
        return True
    if hasattr(entry, "is_junction"):                       # Python 3.12+
        return entry.is_junction()
    tag = getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", 0)
    return bool(tag) and tag == 0xA0000003                  # IO_REPARSE_TAG_MOUNT_POINT


def _is_dir_or_raise(path: Path) -> bool:
    """path.is_dir(), but an error other than "not there" (e.g. access denied)
    raises DataFolderError instead of escaping or reading as "no folder"."""
    try:
        return path.is_dir()
    except OSError as e:
        raise DataFolderError(f"could not read {path}: {e}") from None


def relative_paths(root: str | os.PathLike) -> list[str]:
    """Every folder and file under root's applications/, trash/ and backups/,
    as paths relative to root. Links and junctions are listed, not followed.

    A folder that cannot be listed raises DataFolderError: a partial list
    would let a too-long path through the move check.
    """
    root = Path(root)
    out: list[str] = []
    stack = [Path(d) for d in MOVE_CHECK_DIRS if _is_dir_or_raise(root / d)]
    while stack:
        rel_dir = stack.pop()
        try:
            with os.scandir(root / rel_dir) as it:
                entries = list(it)
        except OSError as e:
            raise DataFolderError(f"could not read {root / rel_dir}: {e}") from None
        out.append(str(rel_dir))
        for entry in entries:
            rel = rel_dir / entry.name
            out.append(str(rel))
            try:
                walk_in = entry.is_dir(follow_symlinks=False) and not _entry_is_link(entry)
            except OSError as e:
                raise DataFolderError(f"could not read {root / rel}: {e}") from None
            if walk_in:
                out.pop()                     # appended again when the folder is listed
                stack.append(rel)
    return out


def paths_too_long(new_root: str | os.PathLike,
                   sources: Iterable[str | os.PathLike]) -> list[tuple[str, int]]:
    """(relative path, length) for each name under the sources' applications/,
    trash/ and backups/ whose full path under new_root would exceed
    WIN_MAX_PATH UTF-16 units (wlen). Longest first; [] when everything fits.
    Only reads the sources; never creates, moves or changes anything."""
    new_root = Path(new_root)
    found: dict[str, int] = {}
    for src in sources:
        for rel in relative_paths(src):
            units = wlen(str(new_root / rel))
            if units > WIN_MAX_PATH:
                found[rel] = units
    return sorted(found.items(), key=lambda kv: (-kv[1], kv[0]))


def check_move_target(new_root: str | os.PathLike,
                      sources: Iterable[str | os.PathLike]) -> None:
    """Raise PathsTooLong if the sources' names would not fit under new_root.

    Used when Settings changes the data folder: the sources are the current
    data folder (about to be moved) and the new folder if it already holds
    data (already moved). The tracker never moves the folder itself."""
    too_long = paths_too_long(new_root, sources)
    if too_long:
        raise PathsTooLong(Path(new_root), too_long)


# ---------------------------------------------------------------- names

def wlen(text: str) -> int:
    """Length as Windows counts it for the path limit (UTF-16 code units)."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _wcut(text: str, max_units: int) -> str:
    """Longest prefix of text with wlen() <= max_units; never splits a character."""
    used = 0
    for i, ch in enumerate(text):
        used += 2 if ord(ch) > 0xFFFF else 1
        if used > max_units:
            return text[:i]
    return text


_DROP_CATEGORIES = {"Cc", "Cf", "Cs", "Co", "Cn", "So", "Sk"}


def _clean_text(text: Any) -> str:
    """NFC text without control/format chars, surrogates or symbols (emoji).

    Letters with diacritics (é, ệ) are kept; emoji, their variation selectors
    and joiners are dropped.
    """
    s = unicodedata.normalize("NFKC", str(text or ""))
    out = [ch for ch in s
           if unicodedata.category(ch) not in _DROP_CATEGORIES
           and not (0xFE00 <= ord(ch) <= 0xFE0F)]
    return unicodedata.normalize("NFC", "".join(out))


def _slug(text: Any, max_len: int) -> str:
    s = _clean_text(text)
    s = "".join("-" if (c in _WIN_FORBIDDEN or c.isspace() or c in ".,;'`~!@#$%^&()[]{}=+")
                else c for c in s)
    s = re.sub(r"-{2,}", "-", s).strip("-_")
    s = _wcut(s, max_len).rstrip("-_. ")
    return s


def _avoid_reserved(name: str) -> str:
    stem = name.split(".", 1)[0].rstrip(" ")
    if stem.upper() in _WIN_RESERVED:
        return "_" + name
    return name


def folder_name(day: date | str, company: Any, title: Any, short_id: str) -> str:
    """'<date>_<company>_<title>_<4char>', Windows-safe, at most 60 characters."""
    d = day.isoformat() if isinstance(day, date) else str(day)[:10]
    if not _DATE_RE.match(d):
        raise ValueError(f"bad date for folder name: {day!r}")
    sid = re.sub(r"[^0-9a-zA-Z]", "", short_id)[:4] or "0000"
    budget = FOLDER_NAME_MAX - len(d) - len(sid) - 3
    comp = _slug(company, 16) or "unknown"
    tit = _slug(title, max(8, budget - wlen(comp))) or "untitled"
    return _avoid_reserved(f"{d}_{comp}_{tit}_{sid}")


def _fit(stem: str, ext: str, max_len: int, max_bytes: int = FILE_NAME_MAX_BYTES) -> str:
    """Shorten stem so stem+ext fits max_len characters (UTF-16 units, as Windows
    counts them) and max_bytes UTF-8 bytes."""
    stem = _wcut(stem, max(1, max_len - wlen(ext)))
    while len((stem + ext).encode("utf-8")) > max_bytes and len(stem) > 1:
        stem = stem[:-1]
    return stem.rstrip(" .") or "file"


def safe_filename(name: Any, max_len: int = FILE_NAME_MAX) -> str:
    """A Windows/macOS-safe single path component that keeps the extension.

    At most max_len characters (UTF-16 units) and FILE_NAME_MAX_BYTES UTF-8 bytes.
    """
    s = _clean_text(Path(str(name or "").replace("\\", "/")).name)
    s = "".join("_" if (c in _WIN_FORBIDDEN or ord(c) < 32 or ord(c) == 127) else c for c in s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    if not s or set(s) <= {".", "_"}:
        s = "file"
    stem, dot, ext = s.rpartition(".")
    if not dot or not stem:
        stem, ext = s, ""
    ext = ("." + _wcut(ext, 10)) if ext else ""
    return _avoid_reserved(_fit(stem, ext, max_len) + ext)


def extension_of(name: str) -> str:
    return Path(str(name)).suffix.lower()


# ---------------------------------------------------------------- uploads

def sniff_ok(ext: str, head: bytes) -> bool:
    """Do the first bytes match the claimed extension?"""
    ext = ext.lower()
    if ext == ".pdf":
        return head.lstrip(b" \t\r\n\f").removeprefix(b"\xef\xbb\xbf") \
            .lstrip(b" \t\r\n\f").startswith(b"%PDF-")
    if ext in (".docx", ".odt"):
        return head.startswith(_ZIP_MAGIC)
    if ext == ".doc":
        return head.startswith(_OLE_MAGIC)
    if ext == ".rtf":
        return head.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"{\\rtf")
    if ext in (".txt", ".md"):
        if head.startswith((b"\xff\xfe", b"\xfe\xff")):
            return True                      # UTF-16 with BOM
        if head.startswith((_ZIP_MAGIC, _OLE_MAGIC, b"%PDF", b"MZ", b"\x7fELF")):
            return False
        return b"\x00" not in head
    return False


def validate_upload(original_name: str, head: bytes, size: int | None) -> str:
    """Raise UploadRejected unless the file is allowed. Returns the extension."""
    ext = extension_of(original_name)
    if ext not in ALLOWED_EXTENSIONS:
        raise UploadRejected(
            f"file type {ext or '(none)'} not allowed; use {', '.join(ALLOWED_EXTENSIONS)}")
    if size is not None and size > MAX_UPLOAD_BYTES:
        raise UploadRejected("file is larger than 20 MB")
    if size == 0 or not head:
        raise UploadRejected("file is empty")
    if not sniff_ok(ext, head):
        raise UploadRejected(f"file contents do not look like a {ext} file")
    return ext


def sha256_file(path: str | os.PathLike) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- atomic writes

def _replace_with_retry(src: str, dst: Path) -> None:
    # Sync clients (OneDrive) and virus scanners can hold a file for a moment.
    for attempt in range(5):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.1 * (2 ** attempt))


def move_no_copy(src: Path, dst: Path, attempts: int = 5) -> None:
    """Rename src to dst (same volume), all or nothing.

    Never falls back to copy + delete (shutil.move does, and a file held open
    by Word/Acrobat/OneDrive then stops it half-way, leaving a folder without
    its application.json). Retries briefly; raises FileInUse if still locked.
    """
    if dst.exists():
        raise FileExistsError(dst)
    for attempt in range(attempts):
        try:
            os.rename(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise FileInUse() from None
            time.sleep(0.1 * (2 ** attempt))


def atomic_write_bytes(path: str | os.PathLike, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        _replace_with_retry(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_text(path: str | os.PathLike, text: str, encoding: str = "utf-8") -> None:
    atomic_write_bytes(path, text.encode(encoding, errors="replace"))


def atomic_write_json(path: str | os.PathLike, data: Any) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _copy_limited(src: BinaryIO, dst_path: Path, limit: int) -> tuple[int, str]:
    """Copy a stream into dst_path atomically; abort above `limit` bytes."""
    h = hashlib.sha256()
    total = 0
    fd, tmp = tempfile.mkstemp(dir=dst_path.parent, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = src.read(1 << 20)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise UploadRejected("file is larger than 20 MB")
                h.update(chunk)
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        _replace_with_retry(tmp, dst_path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return total, h.hexdigest()


# ---------------------------------------------------------------- records

def _empty_jd() -> dict:
    return {"file": None, "fetched_from": None, "fetched_at": None, "edited": False,
            "missing": True}


def normalize_record(rec: dict) -> dict:
    """Fill defaults so records written by older versions or edited by hand load."""
    if not isinstance(rec, dict) or not isinstance(rec.get("id"), str) or not rec["id"]:
        raise ValueError("record has no id")
    out = copy.deepcopy(rec)
    out.setdefault("schema", SCHEMA_VERSION)
    out.setdefault("job_id", None)
    out.setdefault("source", "manual" if out["job_id"] is None else "scraped")
    snap = out.get("job_snapshot")
    out["job_snapshot"] = snap if isinstance(snap, dict) else {}
    hist = out.get("status_history")
    out["status_history"] = [h for h in hist if isinstance(h, dict)] if isinstance(hist, list) else []
    if not isinstance(out.get("status"), str) or not out["status"]:
        out["status"] = out["status_history"][-1].get("status", "Saved") if out["status_history"] else "Saved"
    jd = out.get("jd")
    base = _empty_jd()
    if isinstance(jd, dict):
        base.update({k: jd.get(k, base[k]) for k in base})
        base["missing"] = not base["file"] if "missing" not in jd else bool(jd["missing"])
    out["jd"] = base
    files = out.get("files")
    out["files"] = [f for f in files if isinstance(f, dict) and f.get("file")] if isinstance(files, list) else []
    for key in ("contact", "notes"):
        if not isinstance(out.get(key), str):
            out[key] = "" if out.get(key) is None else str(out[key])
    for key in ("follow_up", "date_applied", "snooze_until", "posting_closed_on"):
        out.setdefault(key, None)
    links = out.get("job_links")
    out["job_links"] = links if isinstance(links, list) else []
    out.setdefault("created_at", None)
    out.setdefault("updated_at", out["created_at"])
    return out


def is_web_url(value: Any) -> bool:
    return isinstance(value, str) and bool(re.match(r"^https?://[^\s]+$", value.strip(), re.I))


def snapshot_of(job: dict) -> dict:
    """The job fields kept with the record so it survives the posting closing.

    A url that is not http(s) (e.g. javascript:) is dropped.
    """
    snap = {}
    for k in SNAPSHOT_FIELDS:
        v = job.get(k)
        if k == "tags":
            v = [str(t) for t in v] if isinstance(v, list) else []
        elif v is not None:
            v = str(v)
        if k == "url" and v is not None:
            v = v.strip() if is_web_url(v) else None
        snap[k] = v
    return snap


def files_by_hash(records: Iterable[dict]) -> dict[str, list[dict]]:
    """sha256 -> [{app_id, file, original_name, kind, added_at, company, title}]."""
    out: dict[str, list[dict]] = {}
    for rec in records:
        snap = rec.get("job_snapshot") or {}
        for f in rec.get("files") or []:
            sha = f.get("sha256")
            if not sha:
                continue
            out.setdefault(sha, []).append({
                "app_id": rec["id"], "file": f.get("file"), "kind": f.get("kind"),
                "original_name": f.get("original_name"), "added_at": f.get("added_at"),
                "company": snap.get("company"), "title": snap.get("title"),
                "date_applied": rec.get("date_applied"),
            })
    return out


class Store:
    """All reads and writes of application folders.

    `clock` returns the local naive datetime used for timestamps (tests inject it).

    create=True (the default; tests, `--data-folder`) makes the folder and its
    subfolders as needed. create=False is for a folder that was set up before:
    if it or its applications/ folder is gone (renamed, moved, not synced yet)
    DataFolderMissing is raised instead of quietly starting an empty folder.
    """

    def __init__(self, data_folder: str | os.PathLike, *,
                 clock: Callable[[], datetime] = now_local,
                 statuses: Iterable[str] = STATUSES,
                 repo_root: Path | None = None, create: bool = True):
        self.root = check_data_folder(data_folder, repo_root=repo_root)
        # Longest file name that keeps every path under WIN_MAX_PATH (>= MIN_FILE_NAME).
        self.file_name_max = min(FILE_NAME_MAX, WIN_MAX_PATH - wlen(str(self.root)) - _REL_DIR_MAX)
        self.clock = clock
        self.statuses = tuple(statuses)
        self.applications_dir = self.root / APPLICATIONS
        self.trash_dir = self.root / TRASH
        self.backups_dir = self.root / BACKUPS
        if create:
            for d in (self.applications_dir, self.trash_dir, self.backups_dir):
                d.mkdir(parents=True, exist_ok=True)
        else:
            check_layout(self.root)
            for d in (self.trash_dir, self.backups_dir):     # tracker-made; safe to remake
                d.mkdir(exist_ok=True)
        self._lock = threading.RLock()
        self._folders: dict[str, Path] = {}

    # ------------------------------------------------------------ lookup

    def _read_record(self, folder: Path) -> dict:
        # utf-8-sig: a hand edit (e.g. PowerShell 5 Set-Content) may add a BOM.
        with open(folder / RECORD_FILE, encoding="utf-8-sig") as f:
            return normalize_record(json.load(f))

    def scan(self) -> tuple[list[tuple[Path, dict]], list[tuple[Path, str]]]:
        """(folder, record) for every readable folder, plus (folder, error) for bad ones."""
        good, bad = [], []
        seen: dict[str, Path] = {}
        if not self.applications_dir.is_dir():
            return good, bad
        for folder in sorted(self.applications_dir.iterdir()):
            if not folder.is_dir() or not (folder / RECORD_FILE).is_file():
                continue
            try:
                rec = self._read_record(folder)
            except (OSError, ValueError) as e:
                log.warning("unreadable application %s: %s", folder.name, e)
                bad.append((folder, str(e)))
                continue
            if rec["id"] in seen:
                bad.append((folder, f"duplicate id {rec['id']} (also in {seen[rec['id']].name})"))
                continue
            seen[rec["id"]] = folder
            good.append((folder, rec))
        with self._lock:
            self._folders = dict(seen)
        return good, bad

    def list_all(self) -> list[dict]:
        return [rec for _, rec in self.scan()[0]]

    def folder_of(self, app_id: str) -> Path:
        if not isinstance(app_id, str) or not re.fullmatch(r"[0-9a-fA-F-]{8,64}", app_id):
            raise NotFound(f"no application {app_id!r}")
        folder = self._folders.get(app_id)
        if folder is not None:
            try:
                with open(folder / RECORD_FILE, encoding="utf-8-sig") as f:
                    data = json.load(f)
                if isinstance(data, dict) and data.get("id") == app_id:
                    return folder
            except (OSError, ValueError):
                pass
        self.scan()
        folder = self._folders.get(app_id)
        if folder is None:
            raise NotFound(f"no application {app_id!r}")
        return folder

    def load(self, app_id: str) -> dict:
        return self._read_record(self.folder_of(app_id))

    def find_by_job_id(self, job_id: str) -> dict | None:
        for rec in self.list_all():
            if job_id and rec.get("job_id") == job_id:
                return rec
        return None

    # ------------------------------------------------------------ create

    def _new_record(self, *, job_id: str | None, source: str, snapshot: dict, status: str,
                    on: date | None, note: str,
                    interview_at: str | datetime | None = None) -> dict:
        self._check_status(status)
        iv = _check_datetime("interview_at", interview_at)
        if iv and status != "Interview":
            raise ValueError("interview_at is only allowed on Interview")
        now = self.clock()
        app_id = str(uuid.uuid4())
        day = on or now.date()
        at = iso(datetime.combine(day, now.time())) if on else iso(now)
        first = {"status": status, "at": at, "note": note or ""}
        if iv:
            first["interview_at"] = iv
        rec = normalize_record({
            "id": app_id, "schema": SCHEMA_VERSION, "job_id": job_id, "source": source,
            "job_snapshot": snapshot, "status": status,
            "status_history": [first],
            "date_applied": None if status in _NOT_APPLIED else day.isoformat(),
            "jd": _empty_jd(), "files": [], "contact": "", "follow_up": None, "notes": "",
            "snooze_until": None, "posting_closed_on": None, "job_links": [],
            "created_at": iso(now), "updated_at": iso(now),
        })
        name = folder_name(day, snapshot.get("company"), snapshot.get("title"), app_id[:4])
        with self._lock:
            folder = self.applications_dir / name
            n = 2
            while folder.exists():
                suffix = f"-{n}"
                folder = self.applications_dir / (_wcut(name, FOLDER_NAME_MAX - len(suffix))
                                                  + suffix)
                n += 1
            folder.mkdir()                 # never parents: a vanished root stays gone
            atomic_write_json(folder / RECORD_FILE, rec)
            self._folders[app_id] = folder
        return rec

    def create_from_job(self, job: dict, *, status: str = "Saved", on: date | None = None,
                        note: str = "", interview_at: str | datetime | None = None) -> dict:
        """New record for a scraped job (a jobs.json/closed.json row).

        interview_at (status Interview only) goes on the first history entry,
        in the same single write. Raises DuplicateApplication if that job_id
        is already tracked.
        """
        job_id = job.get("id") if isinstance(job, dict) else None
        if not isinstance(job_id, str) or not job_id.strip():
            raise ValueError("job has no id")
        with self._lock:
            existing = self.find_by_job_id(job_id)
            if existing:
                raise DuplicateApplication(job_id, existing["id"])
            return self._new_record(job_id=job_id, source="scraped", snapshot=snapshot_of(job),
                                    status=status, on=on, note=note, interview_at=interview_at)

    def create_manual(self, *, company: str, title: str, url: str = "", location: str = "",
                      status: str = "Saved", on: date | None = None, note: str = "",
                      interview_at: str | datetime | None = None) -> dict:
        """New record for a job the scraper does not cover (job_id null, source manual).
        interview_at as in create_from_job."""
        company, title = str(company or "").strip(), str(title or "").strip()
        if not company or not title:
            raise ValueError("company and title are required")
        url = str(url or "").strip()
        if url and not is_web_url(url):
            raise ValueError("link must start with http:// or https://")
        snap = snapshot_of({"company": company, "title": title, "url": url or None,
                            "location": str(location or "").strip() or None})
        return self._new_record(job_id=None, source="manual", snapshot=snap, status=status,
                                on=on, note=note, interview_at=interview_at)

    # ------------------------------------------------------------ update

    def _check_status(self, status: str) -> None:
        if status not in self.statuses:
            raise ValueError(f"unknown status {status!r}")

    def _save(self, folder: Path, rec: dict) -> dict:
        rec["updated_at"] = iso(self.clock())
        atomic_write_json(folder / RECORD_FILE, rec)
        return rec

    def _mutate(self, app_id: str, fn: Callable[[dict, Path], None]) -> dict:
        with self._lock:
            folder = self.folder_of(app_id)
            rec = self._read_record(folder)
            fn(rec, folder)
            return self._save(folder, rec)

    def update(self, app_id: str, **fields: Any) -> dict:
        """Edit contact, follow_up, notes, date_applied, snooze_until,
        posting_closed_on or job_snapshot (merged). Unknown fields raise."""
        bad = set(fields) - set(EDITABLE_FIELDS)
        if bad:
            raise ValueError(f"not editable: {', '.join(sorted(bad))}")
        clean: dict[str, Any] = {}
        for k, v in fields.items():
            if k in ("contact", "notes"):
                clean[k] = "" if v is None else str(v)
                if len(clean[k]) > 100_000:
                    raise ValueError(f"{k} is too long")
            elif k in ("follow_up", "date_applied", "snooze_until", "posting_closed_on"):
                clean[k] = _check_day(k, v)
            elif k == "job_snapshot":
                if not isinstance(v, dict):
                    raise ValueError("job_snapshot must be an object")
                url = v.get("url")
                if url not in (None, "") and not is_web_url(url):
                    raise ValueError("link must start with http:// or https://")
                if url == "":
                    v = {**v, "url": None}
                clean[k] = {kk: vv for kk, vv in snapshot_of({**v}).items() if kk in v}

        def apply(rec: dict, _folder: Path) -> None:
            for k, v in clean.items():
                if k == "job_snapshot":
                    rec["job_snapshot"].update(v)
                else:
                    rec[k] = v
        return self._mutate(app_id, apply)

    def set_status(self, app_id: str, status: str, *, note: str = "",
                   interview_at: str | datetime | None = None,
                   at: datetime | None = None) -> dict:
        """Append a status entry with a timestamp. interview_at only on Interview."""
        self._check_status(status)
        iv = _check_datetime("interview_at", interview_at)
        if iv and status != "Interview":
            raise ValueError("interview_at is only allowed on Interview")
        when = at or self.clock()

        def apply(rec: dict, _folder: Path) -> None:
            if rec["status"] == status and not iv and not note:
                return
            entry = {"status": status, "at": iso(when), "note": str(note or "")}
            if iv:
                entry["interview_at"] = iv
            rec["status_history"].append(entry)
            rec["status"] = status
            rec["snooze_until"] = None
            if status not in _NOT_APPLIED and not rec.get("date_applied"):
                rec["date_applied"] = when.date().isoformat()
        return self._mutate(app_id, apply)

    def snooze(self, app_id: str, days: int = 7, today: date | None = None) -> dict:
        day = (today or self.clock().date()) + timedelta(days=int(days))
        return self.update(app_id, snooze_until=day.isoformat())

    def link_job(self, app_id: str, job: dict) -> dict:
        """Point the record at a reposted job. Keeps the history and logs the change."""
        new_id = job.get("id") if isinstance(job, dict) else None
        if not isinstance(new_id, str) or not new_id:
            raise ValueError("job has no id")
        with self._lock:
            other = self.find_by_job_id(new_id)
            if other and other["id"] != app_id:
                raise DuplicateApplication(new_id, other["id"])

            def apply(rec: dict, _folder: Path) -> None:
                rec["job_links"].append({
                    "from": rec.get("job_id"), "to": new_id, "at": iso(self.clock()),
                    "previous_snapshot": copy.deepcopy(rec["job_snapshot"]),
                })
                rec["job_id"] = new_id
                rec["source"] = "scraped"
                rec["job_snapshot"] = snapshot_of(job)
                rec["posting_closed_on"] = None
            return self._mutate(app_id, apply)

    # ------------------------------------------------------------ JD

    def save_jd(self, app_id: str, markdown: str, *, html: str | None = None,
                fetched_from: str | None = None, fetched_at: str | None = None,
                edited: bool = False) -> dict:
        """Write job_description.md (and the original HTML, if given)."""
        if not isinstance(markdown, str) or not markdown.strip():
            raise ValueError("job description is empty")
        if len(markdown) > 2_000_000 or (html and len(html) > 5_000_000):
            raise ValueError("job description is too long")

        def apply(rec: dict, folder: Path) -> None:
            atomic_write_text(folder / JD_MD, markdown)
            if html is not None:
                atomic_write_text(folder / JD_HTML, html)
            rec["jd"] = {"file": JD_MD, "fetched_from": fetched_from,
                         "fetched_at": fetched_at or (iso(self.clock()) if fetched_from else None),
                         "edited": bool(edited), "missing": False}
        return self._mutate(app_id, apply)

    def mark_jd_missing(self, app_id: str) -> dict:
        def apply(rec: dict, folder: Path) -> None:
            if not (folder / JD_MD).is_file():
                rec["jd"] = {**rec["jd"], "file": None, "missing": True}
        return self._mutate(app_id, apply)

    def read_jd(self, app_id: str) -> str | None:
        folder = self.folder_of(app_id)
        try:
            return (folder / JD_MD).read_text(encoding="utf-8-sig", errors="replace")
        except FileNotFoundError:
            return None

    # ------------------------------------------------------------ files

    def add_file(self, app_id: str, src: str | os.PathLike | bytes | BinaryIO,
                 original_name: str | None = None, *, kind: str = "cv") -> dict:
        """Copy a CV/cover letter/other file into the application folder.

        `src` is a path (copied, never moved), bytes, or a readable binary
        stream (the API's upload). Returns the new `files` entry.
        """
        if kind not in FILE_KINDS:
            raise ValueError(f"kind must be one of {', '.join(FILE_KINDS)}")
        if isinstance(src, (str, os.PathLike)):
            src_path = Path(src)
            original_name = original_name or src_path.name
            size = src_path.stat().st_size
            with open(src_path, "rb") as f:
                head = f.read(SNIFF_BYTES)
            opener: Callable[[], BinaryIO] = lambda: open(src_path, "rb")
        elif isinstance(src, (bytes, bytearray)):
            data = bytes(src)
            size, head = len(data), data[:SNIFF_BYTES]
            opener = lambda: io.BytesIO(data)
        else:
            stream = src
            head = stream.read(SNIFF_BYTES)
            size = None                       # unknown; enforced while copying
            opener = lambda: _Prefixed(head, stream)
        if not original_name:
            raise ValueError("original file name is required")
        validate_upload(original_name, head, size)
        prefix = KIND_PREFIX[kind]
        clean = safe_filename(original_name, self.file_name_max - len(prefix))
        stem, ext = os.path.splitext(prefix + clean)
        with self._lock:
            folder = self.folder_of(app_id)
            target = self._unique_in(folder, stem, ext)
            with opener() as stream_in:
                _size, sha = _copy_limited(stream_in, target, MAX_UPLOAD_BYTES)
            entry = {"kind": kind, "file": target.name,
                     "original_name": _clean_text(Path(str(original_name)).name)[:255],
                     "sha256": sha, "size": _size, "added_at": iso(self.clock())}
            try:
                self._mutate(app_id, lambda rec, _f: rec["files"].append(entry))
            except BaseException:
                target.unlink(missing_ok=True)
                raise
        return entry

    def _unique_in(self, folder: Path, stem: str, ext: str) -> Path:
        """folder/<stem><ext>, or '<stem> (n)<ext>' if taken; within file_name_max."""
        taken = {p.name.casefold() for p in folder.iterdir()} if folder.is_dir() else set()
        n = 1
        while True:
            tail = (f" ({n})" if n > 1 else "") + ext
            name = _fit(stem, tail, self.file_name_max) + tail
            if name.casefold() not in taken and name.casefold() not in RESERVED_FILES:
                return folder / name
            n += 1

    def remove_file(self, app_id: str, name: str) -> dict:
        """Move one attached file to trash/<folder> - files/ and drop it from the record.

        Raises FileInUse (and changes nothing) if the file is open elsewhere.
        """
        path = self.resolve_file(app_id, name)
        if path.name.casefold() in RESERVED_FILES:
            raise ValueError("use the JD actions for the job description")
        with self._lock:
            folder = self.folder_of(app_id)
            rec = self._read_record(folder)
            bin_dir = self.trash_dir / f"{_wcut(folder.name, TRASH_NAME_MAX - 8)} - files"
            made = not bin_dir.exists()
            self.trash_dir.mkdir(exist_ok=True)
            bin_dir.mkdir(exist_ok=True)
            stem, ext = os.path.splitext(path.name)
            dest = self._unique_in(bin_dir, stem, ext)
            try:
                move_no_copy(path, dest)
            except BaseException:
                if made:
                    try:
                        bin_dir.rmdir()
                    except OSError:
                        pass
                raise
            rec["files"] = [f for f in rec["files"] if f.get("file") != path.name]
            try:
                return self._save(folder, rec)
            except BaseException:
                try:
                    move_no_copy(dest, path)        # put it back: record and folder agree
                except (OSError, TrackerError):
                    log.error("could not restore %s from trash", path.name)
                raise

    def resolve_file(self, app_id: str, name: str) -> Path:
        """The path of `name` inside the application's folder, or NotFound.

        Only a bare file name is accepted: no separators, '..', drive letters or
        absolute paths; the resolved path must stay inside the folder.
        """
        folder = self.folder_of(app_id)
        if (not isinstance(name, str) or not name or name in (".", "..")
                or any(c in name for c in "/\\:\x00") or name != name.strip()
                or Path(name).name != name):
            raise NotFound("bad file name")
        path = (folder / name).resolve()
        base = folder.resolve()
        if path.parent != base or not path.is_file():
            raise NotFound(f"no file {name!r}")
        return path

    def find_by_sha256(self, sha: str, *, exclude_app: str | None = None) -> list[dict]:
        """Other uses of the same file content (for "Same CV as used for N other ...")."""
        sha = (sha or "").lower()
        if not _SHA_RE.match(sha):
            return []
        return [u for u in files_by_hash(self.list_all()).get(sha, [])
                if u["app_id"] != exclude_app]

    # ------------------------------------------------------------ delete

    def _unique_trash(self, name: str) -> Path:
        """trash/<name>, or '<name> (<time stamp>[-n])'; at most TRASH_NAME_MAX chars."""
        self.trash_dir.mkdir(exist_ok=True)
        target = self.trash_dir / _wcut(name, TRASH_NAME_MAX)
        stamp = self.clock().strftime("%Y%m%d-%H%M%S")
        n = 1
        while target.exists():
            suffix = f" ({stamp})" if n == 1 else f" ({stamp}-{n})"
            target = self.trash_dir / (_wcut(name, TRASH_NAME_MAX - len(suffix)).rstrip(" .")
                                       + suffix)
            n += 1
        return target

    def delete(self, app_id: str) -> Path:
        """Move the whole application folder to trash/ in one rename. Returns its new path.

        Raises FileInUse (and changes nothing) if a file in it is open elsewhere.
        """
        with self._lock:
            folder = self.folder_of(app_id)
            dest = self._unique_trash(folder.name)
            move_no_copy(folder, dest)
            self._folders.pop(app_id, None)
            return dest


class _Prefixed(io.RawIOBase):
    """A stream that first yields already-read bytes, then the rest of `stream`."""

    def __init__(self, head: bytes, stream: BinaryIO):
        self._head = head
        self._stream = stream

    def readable(self) -> bool:
        return True

    def read(self, n: int = -1) -> bytes:
        if self._head:
            if n is None or n < 0:
                out, self._head = self._head + self._stream.read(), b""
                return out
            out, self._head = self._head[:n], self._head[n:]
            return out
        return self._stream.read(n)

    def close(self) -> None:          # the caller owns the stream
        super().close()
