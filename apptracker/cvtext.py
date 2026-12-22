"""CV text extraction for the search index (TRACKER_SPEC.md section 5.2).

    extract_text(path) -> (text | None, note)
    extract_text_with_timeout(path, seconds=20) -> (text | None, note)

Everything runs locally; nothing is sent anywhere. Both are advisory: they
never raise on bad input, so a CV that can't be read never blocks a save.
There is no JD-CV keyword match (dropped 2026-12-22: the user reads the job
description and applies by hand); the text only feeds the search index.

extract_text reads .pdf (pypdf), .docx (python-docx, else mammoth) and
.txt/.md (UTF-8, else Windows-1252, else Latin-1). On success the note is "".
Other types (.doc, .rtf, .odt, ...) and unreadable files give (None, <why>),
e.g. "could not read the PDF (PdfReadError)" or "can't read .doc files"; the
caller adds what that means (apptracker/api.py: "its text is not searchable").
Work is bounded: at most MAX_CHARS characters of text are kept (reading stops
there), at most MAX_PDF_PAGES pages; a PDF page whose decoded content stream
is over MAX_PDF_PAGE_CONTENT bytes is skipped and reading stops after
MAX_PDF_TOTAL_CONTENT bytes in all; a .docx whose parts would unpack to more
than MAX_DOCX_UNCOMPRESSED bytes (or has more than MAX_DOCX_ENTRIES parts) is
refused before it is opened. Content that is slow in other ways (fonts, form
XObjects) is not bounded here: callers such as the local server use
extract_text_with_timeout(), which runs extract_text in a separate process and
kills it after `seconds` (0 to MAX_TIMEOUT; anything else -> DEFAULT_TIMEOUT).
"""
from __future__ import annotations

import logging
import math
import multiprocessing
import re
import unicodedata
import zipfile
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

MAX_BYTES = 25 * 1024 * 1024        # uploads are capped at 20 MB; this is a backstop
MAX_PDF_PAGES = 60
MAX_CHARS = 200_000                  # a CV is < 20k characters
MAX_PDF_PAGE_CONTENT = 2 * 1024 * 1024
MAX_PDF_TOTAL_CONTENT = 10 * 1024 * 1024
MAX_DOCX_UNCOMPRESSED = 50 * 1024 * 1024
MAX_DOCX_ENTRIES = 2000
DEFAULT_TIMEOUT = 20.0               # seconds, extract_text_with_timeout
MAX_TIMEOUT = 600.0

_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_MARKS_RE = re.compile("[\u2122\u00ae\u00a9\u2120]")


# ---------------------------------------------------------------- extraction

def extract_text(path: str | Path) -> tuple[str | None, str]:
    """(text, "") on success, else (None, a short note for the UI). Never raises."""
    try:
        p = Path(path)
        ext = p.suffix.lower()
        if ext not in (".pdf", ".docx", ".txt", ".md"):
            return None, f"can't read {ext} files" if ext else \
                "can't read files without an extension"
        if not p.is_file():
            return None, "file not found"
        if p.stat().st_size > MAX_BYTES:
            return None, "file is too large to read"
        if ext == ".pdf":
            text, note = _pdf(p)
        elif ext == ".docx":
            text, note = _docx(p)
        else:
            text, note = _plain(p), ""
        if text is None:
            return None, note
        text = _tidy(text[:MAX_CHARS])
        if not text.strip():
            return None, ("no text found in this PDF (scanned image?)" if ext == ".pdf"
                          else "no text found in this file")
        return text, ""
    except Exception as exc:  # anything at all: advisory feature, never fail the save
        log.info("CV text extraction failed for %s: %s", path, exc)
        return None, f"could not read the CV ({type(exc).__name__})"


def extract_text_with_timeout(path: str | Path, seconds: Any = DEFAULT_TIMEOUT, *,
                              reader: Callable[[str], Any] | None = None,
                              ) -> tuple[str | None, str]:
    """extract_text in a separate process, killed after `seconds`. Same return
    values; a timeout gives (None, "reading the CV took longer than 20 s").
    Never raises, and leaves no child process behind. Costs a process start
    (about a second on Windows), so use it where a hostile or broken file must
    not hang the caller (the local server).

    `reader` replaces extract_text in the child (tests use it to simulate a
    reader that hangs); it must be a module-level function, importable in a
    fresh process."""
    seconds = _timeout(seconds)
    receiver = sender = None
    try:
        ctx = multiprocessing.get_context("spawn")
        receiver, sender = ctx.Pipe(duplex=False)
        proc = ctx.Process(target=_extract_child, args=(str(path), sender, reader),
                           name="cvtext-extract", daemon=True)
        proc.start()
    except Exception as exc:
        log.warning("could not start the CV reader process: %s", exc)
        for conn in (receiver, sender):
            try:
                if conn is not None:
                    conn.close()
            except Exception:
                pass
        return None, f"could not start the CV reader ({type(exc).__name__})"
    sender.close()
    result: Any = (None, f"reading the CV took longer than {seconds:g} s")
    try:
        if receiver.poll(seconds):
            result = receiver.recv()
    except Exception as exc:          # EOFError: the child died without answering
        log.info("CV reader process failed: %s", exc)
        result = (None, "the CV reader stopped unexpectedly")
    finally:
        receiver.close()
        _stop(proc)
    if (isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], str)
            and (result[0] is None or isinstance(result[0], str))):
        return result
    return None, "the CV reader returned nothing usable"


def _timeout(value: Any) -> float:
    """seconds as a float in [0, MAX_TIMEOUT]; junk, NaN -> DEFAULT_TIMEOUT."""
    try:
        seconds = float(value)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_TIMEOUT
    if math.isnan(seconds):
        return DEFAULT_TIMEOUT
    return min(max(0.0, seconds), MAX_TIMEOUT)


def _extract_child(path: str, conn: Any, reader: Callable[[str], Any] | None = None) -> None:
    try:
        conn.send((reader or extract_text)(path))
    except Exception:                 # e.g. the pipe is gone: nothing to report to
        pass
    finally:
        conn.close()


def _stop(proc: Any) -> None:
    proc.join(0.5)
    if proc.is_alive():
        proc.terminate()
        proc.join(2)
    if proc.is_alive():
        proc.kill()
        proc.join(2)
    try:
        proc.close()                  # frees its handles; fails only if still running
    except Exception:
        pass


def _pdf(path: Path) -> tuple[str | None, str]:
    try:
        from pypdf import PdfReader
    except ImportError:
        return None, "pypdf is not installed"
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            try:
                if not reader.decrypt(""):
                    return None, "the PDF is password-protected"
            except Exception:
                return None, "the PDF is encrypted"
        parts: list[str] = []
        chars = content = skipped = 0
        too_big = False
        for page in reader.pages[:MAX_PDF_PAGES]:
            size = _page_content_size(page)
            content += size
            if content > MAX_PDF_TOTAL_CONTENT:
                too_big = True
                break
            if size > MAX_PDF_PAGE_CONTENT:
                skipped += 1
                continue
            try:
                text = page.extract_text() or ""
            except Exception as exc:          # one bad page: keep the rest
                log.info("PDF page skipped in %s: %s", path, exc)
                continue
            parts.append(text)
            chars += len(text)
            if chars >= MAX_CHARS:
                break
        text = "\n".join(parts)
        if not text.strip() and (too_big or skipped):
            return None, "the PDF is too complex to read"
        return text, ""
    except Exception as exc:
        return None, f"could not read the PDF ({type(exc).__name__})"


def _page_content_size(page: Any) -> int:
    """Decoded size of a page's content stream(s); over the limit if unreadable."""
    try:
        contents = page.get_contents()
        return 0 if contents is None else len(contents.get_data())
    except Exception:
        return MAX_PDF_PAGE_CONTENT + 1


def _docx_problem(path: Path) -> str | None:
    """Why the .docx must not be opened (zip bomb, not a zip), or None."""
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
    except (zipfile.BadZipFile, OSError, ValueError, EOFError):
        return "the .docx is damaged"
    if len(infos) > MAX_DOCX_ENTRIES:
        return "the .docx has too many parts"
    if sum(max(0, i.file_size) for i in infos) > MAX_DOCX_UNCOMPRESSED:
        return "the .docx unpacks to too much data"
    return None


def _docx(path: Path) -> tuple[str | None, str]:
    problem = _docx_problem(path)
    if problem:
        return None, problem
    errors = []
    try:
        import docx  # python-docx
        doc = docx.Document(str(path))
        parts = [para.text for para in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    parts.append(cell.text)
        for section in doc.sections:
            for part in (section.header, section.footer):
                parts.extend(para.text for para in part.paragraphs)
        return "\n".join(parts), ""
    except ImportError:
        errors.append("python-docx missing")
    except Exception as exc:
        errors.append(type(exc).__name__)
    try:
        import mammoth
        with open(path, "rb") as fh:
            return mammoth.extract_raw_text(fh).value, ""
    except ImportError:
        errors.append("mammoth missing")
    except Exception as exc:
        errors.append(type(exc).__name__)
    return None, f"could not read the .docx ({', '.join(errors)})"


def _plain(path: Path) -> str:
    data = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)[:MAX_CHARS]
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1")[:MAX_CHARS]


def _tidy(text: str) -> str:
    text = _MARKS_RE.sub(" ", str(text))                 # "Passage™" is not "PassageTM"
    text = unicodedata.normalize("NFKC", text)           # ligatures: "ﬁ" -> "fi"
    text = text.encode("utf-8", "replace").decode("utf-8", "replace")
    text = _CTRL_RE.sub(" ", text.replace("\r\n", "\n").replace("\r", "\n"))
    return text


__all__ = ["extract_text", "extract_text_with_timeout", "MAX_CHARS", "DEFAULT_TIMEOUT",
           "MAX_TIMEOUT"]
