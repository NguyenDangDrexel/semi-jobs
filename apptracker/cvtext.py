"""CV text extraction and the JD-CV keyword match (TRACKER_SPEC.md section 5.2).

    extract_text(path) -> (text | None, note)
    extract_text_with_timeout(path, seconds=20) -> (text | None, note)
    keyword_match(jd_markdown, cv_text, filters_path=None, *, company=None)
        -> {"in_cv": [...], "missing": [...]}

Everything runs locally; nothing is sent anywhere. All three are advisory:
they never raise on bad input, so they can never block a save.

extract_text reads .pdf (pypdf), .docx (python-docx, else mammoth) and
.txt/.md (UTF-8, else Windows-1252, else Latin-1). Other types (.doc, .rtf,
.odt, ...) and unreadable files give (None, "<why> - keyword match skipped").
On success the note is "". Work is bounded: at most MAX_CHARS characters of
text are kept (reading stops there), at most MAX_PDF_PAGES pages; a PDF page
whose decoded content stream is over MAX_PDF_PAGE_CONTENT bytes is skipped and
reading stops after MAX_PDF_TOTAL_CONTENT bytes in all; a .docx whose parts
would unpack to more than MAX_DOCX_UNCOMPRESSED bytes (or has more than
MAX_DOCX_ENTRIES parts) is refused before it is opened. Content that is slow
in other ways (fonts, form XObjects) is not bounded here: callers such as the
local server should use extract_text_with_timeout(), which runs extract_text
in a separate process and kills it after `seconds`.

keyword_match collects two kinds of JD terms:
1. role-group terms: every `role_groups.*.include` term of config/filters.yaml
   found in the JD, with classify.py's matching (case-insensitive, word
   boundaries, a space or hyphen matches any run of spaces/hyphens). The
   longest term wins where terms overlap ("thin films" over "thin film");
   forms with the same stem are listed once ("packaging", then not
   "package"). "package" right after benefits/compensation/... is ignored.
2. tool and technique terms:
   - KNOWN_TOOLS (Python, C++, MATLAB, LabVIEW, JMP, Minitab, SolidWorks,
     COMSOL, ...; a short allow-list in this module, shown in its own spelling
     whatever the JD's case, e.g. "Matlab" -> "MATLAB");
   - acronyms ("SEM", "FIB", "PFMEA"), CamelCase names ("LabVIEW") and runs
     of two to four capitalized words ("Ansys Fluent"), after removing common
     job-ad words, months, weekdays, US states, the filters.yaml place names
     and the company's own name and initials ("ADI").
   Text matched by a role-group term is not looked at again ("3D IC" gives no
   "IC"). Markdown link texts and URLs are skipped (names, sites, tickers);
   so is a sentence-initial verb before an acronym ("Use JMP" -> "JMP").
   An acronym or known tool inside a phrase also counts on its own ("Ansys
   Fluent" and "ANSYS"). Title-case labels ("Root Cause:"), headings and
   ALL-CAPS lines only contribute acronyms and known tools. Sentences that
   name the company, and "About <company>" sections, give no capitalized
   phrases (they are business units and slogans, e.g. "Intelligent Edge").
   At most MAX_TOOL_TERMS tool terms.
A term is "in the CV" when the CV text contains it:
- role-group terms: case-insensitive; the last word may take any ending of
  its stem (stem = word minus -ations/-ation/-ings/-ing/-ies/-ied/-es/-ed/-s/
  -y/-e, kept only if 4+ letters), so CV "packaging", "packages" or
  "packaged" satisfy JD "package", and "etching" satisfies "etch";
- known tools: their own spellings (case-insensitive, except Excel, Creo and
  SPICE);
- other tool terms: case-insensitive, except acronyms of 2-3 letters, which
  are case-sensitive ("SEM" is not found in "sem").
Order: role-group terms, then tool terms, each in order of first appearance
in the JD. Deterministic for the same input. The JD Markdown's backslash
escapes (scraper/jd.py) are removed first.
"""
from __future__ import annotations

import logging
import multiprocessing
import re
import unicodedata
import zipfile
from functools import lru_cache
from pathlib import Path
from typing import Any

from scraper.classify import DEFAULT_FILTERS, Matcher, Rules, _norm, load_rules

log = logging.getLogger(__name__)

MAX_BYTES = 25 * 1024 * 1024        # uploads are capped at 20 MB; this is a backstop
MAX_PDF_PAGES = 60
MAX_CHARS = 200_000                  # a CV is < 20k characters
MAX_PDF_PAGE_CONTENT = 2 * 1024 * 1024
MAX_PDF_TOTAL_CONTENT = 10 * 1024 * 1024
MAX_DOCX_UNCOMPRESSED = 50 * 1024 * 1024
MAX_DOCX_ENTRIES = 2000
DEFAULT_TIMEOUT = 20.0               # seconds, extract_text_with_timeout
MAX_TOOL_TERMS = 30
MAX_PHRASE_WORDS = 4                 # longer capitalized runs are title-case prose
SKIPPED = "keyword match skipped"

_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_MARKS_RE = re.compile("[\u2122\u00ae\u00a9\u2120]")


# ---------------------------------------------------------------- extraction

def extract_text(path: str | Path) -> tuple[str | None, str]:
    """(text, "") on success, else (None, a short note for the UI). Never raises."""
    try:
        p = Path(path)
        ext = p.suffix.lower()
        if ext not in (".pdf", ".docx", ".txt", ".md"):
            shown = ext or "files without an extension"
            return None, f"can't read {shown} - {SKIPPED}"
        if not p.is_file():
            return None, f"file not found - {SKIPPED}"
        if p.stat().st_size > MAX_BYTES:
            return None, f"file is too large to read - {SKIPPED}"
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
            what = "this PDF (scanned image?)" if ext == ".pdf" else "this file"
            return None, f"no text found in {what} - {SKIPPED}"
        return text, ""
    except Exception as exc:  # anything at all: advisory feature, never fail the save
        log.info("CV text extraction failed for %s: %s", path, exc)
        return None, f"couldn't read the CV ({type(exc).__name__}) - {SKIPPED}"


def extract_text_with_timeout(path: str | Path,
                              seconds: float = DEFAULT_TIMEOUT) -> tuple[str | None, str]:
    """extract_text in a separate process, killed after `seconds`. Same return
    values; a timeout gives (None, "reading the CV took longer than ... -
    keyword match skipped"). Never raises. Costs a process start (about a
    second on Windows), so use it where a hostile or broken file must not hang
    the caller (the local server)."""
    try:
        seconds = max(0.0, float(seconds))
        ctx = multiprocessing.get_context("spawn")
        receiver, sender = ctx.Pipe(duplex=False)
        proc = ctx.Process(target=_extract_child, args=(str(path), sender),
                           name="cvtext-extract", daemon=True)
        proc.start()
    except Exception as exc:
        log.warning("could not start the CV reader process: %s", exc)
        return None, f"couldn't start the CV reader ({type(exc).__name__}) - {SKIPPED}"
    sender.close()
    result: Any = (None, f"reading the CV took longer than {seconds:g} s - {SKIPPED}")
    try:
        if receiver.poll(seconds):
            result = receiver.recv()
    except Exception as exc:          # EOFError: the child died without answering
        log.info("CV reader process failed: %s", exc)
        result = (None, f"the CV reader stopped unexpectedly - {SKIPPED}")
    finally:
        receiver.close()
        _stop(proc)
    if (isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], str)
            and (result[0] is None or isinstance(result[0], str))):
        return result
    return None, f"the CV reader returned nothing usable - {SKIPPED}"


def _extract_child(path: str, conn: Any) -> None:
    try:
        conn.send(extract_text(path))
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


def _pdf(path: Path) -> tuple[str | None, str]:
    try:
        from pypdf import PdfReader
    except ImportError:
        return None, f"pypdf is not installed - {SKIPPED}"
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            try:
                if not reader.decrypt(""):
                    return None, f"the PDF is password-protected - {SKIPPED}"
            except Exception:
                return None, f"the PDF is encrypted - {SKIPPED}"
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
            return None, f"the PDF is too complex to read - {SKIPPED}"
        return text, ""
    except Exception as exc:
        return None, f"couldn't read the PDF ({type(exc).__name__}) - {SKIPPED}"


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
        return None, f"{problem} - {SKIPPED}"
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
    return None, f"couldn't read the .docx ({', '.join(errors)}) - {SKIPPED}"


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


# ---------------------------------------------------------------- keyword match

_MONTHS = ("january february march april may june july august september october november "
           "december jan feb mar apr jun jul aug sep sept oct nov dec")
_DAYS = "monday tuesday wednesday thursday friday saturday sunday"
# Common words of job ads: never a tool or technique on their own. The verbs
# are capitalized only at the start of a sentence or bullet ("Run Ansys Fluent").
_COMMON = """
a an the and or of for to in on at by with from as is are be been will would can could may might
must should shall do does this that these those it its we our us you your they their he she his
her who what why how when where which all any each every more most other some such no not only
own same so than too very just also about above after again against before below between both
during into out over under until up down off once here there then if while because per via plus
etc e.g i.e new
job jobs description summary overview role roles position positions opportunity opportunities
responsibilities responsibility duties duty qualifications qualification requirements requirement
required preferred minimum basic key skills skill experience experiences education knowledge ability
abilities benefits benefit compensation salary pay range base bonus equity insurance medical dental
vision paid time leave holidays holiday vacation retirement perks wellness relocation travel
equal employer employment eeo affirmative action veteran veterans disability disabilities status
gender race color religion national origin sexual orientation identity age marital protected
team teams company companies department group business organization culture mission values vision
location locations remote hybrid onsite on-site site office headquarters hq
senior sr junior jr staff principal lead leader leadership manager management director head chief
vice president associate assistant specialist analyst scientist scientists engineer engineers
engineering technician intern interns internship internships co-op student students new grad
graduate graduates university college school degree degrees bachelor bachelors bachelor's master
masters master's doctorate phd ph.d bs ms ba ma mba b.s m.s
apply applicant applicants application candidate candidates ideal nice preferred hiring hire
work working worker workers full part time full-time part-time contract temporary permanent
industry industries technology technologies technical system systems solution solutions product
products customer customers client clients partner partners global world worldwide international
inc incorporated llc corp corporation ltd limited co plc gmbh
united states america american usa
day days week weeks month months year years hour hours today
first second third one two three four five
important please note learn join help make build drive support grow growth
we're you'll you're it's what's who's let's
linkedin youtube facebook instagram twitter tiktok glassdoor indeed
people area region
run use perform develop design create conduct own manage analyze characterize collaborate define
establish maintain optimize implement execute provide ensure identify evaluate review prepare
document test operate deliver improve troubleshoot write plan coordinate communicate present train
mentor guide facilitate assist monitor qualify install transfer report investigate validate verify
explore generate utilize leverage familiarity proficiency expertise strong excellent good solid
hands-on demonstrated proven
"""
_ACRONYM_STOP = {
    "US", "USA", "EEO", "EOE", "EEOC", "HR", "PTO", "LLC", "INC", "LTD", "CO", "CORP", "PLC",
    "II", "III", "IV", "VI", "VII", "VIII", "IX", "XI", "XII", "OR", "AND", "THE", "OF", "TO",
    "FAQ", "ADA", "OFCCP", "VEVRAA", "ESPP", "RSU", "RSUS", "URL", "CEO", "CTO", "CFO", "COO",
    "CIO", "VP", "SVP", "EVP", "NASDAQ", "NYSE", "AM", "PM", "EST", "PST", "CST", "MST", "EDT",
    "PDT", "ET", "PT", "CT", "MT", "BS", "MS", "BA", "MBA", "BSC", "MSC", "PHD", "USD", "K",
    "FT", "PTE", "FTE", "DEI", "ID", "OK", "NA", "TBD", "ASAP", "FYI", "FAQS", "LGBTQ", "W2",
    "AI",
}
_ACRONYM_SKIP_RE = re.compile(r"^(?:FY\d+|Q[1-4]|H[12]|\d+K?|[A-Z]\d*)$")
_PACKAGE_NOISE_RE = re.compile(
    r"(?:benefits?|compensation|relocation|pay|salary|rewards?|remuneration|offer|total)"
    r"[\s\-]+$", re.I)
_URL_RE = re.compile(r"(?:https?://|www\.)\S+|\S+@\S+\.\w+", re.I)
_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9+#&]*(?:[\-'’][A-Za-z0-9+#&]+)*")
_LEAD_RE = re.compile(r"[\s*_#>\-+]+$|^[\s*_#>\-+\d.)]+$")
_LABEL_RE = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?([^:\n]{1,60}):")
_POSSESSIVE_RE = re.compile(r"(?<=[A-Za-z])['’][sS]\b")
# An all-caps English word rather than an acronym: 7+ letters with a word ending.
_SHOUTED_WORD_RE = re.compile(r"^(?=[A-Z]{7,}$)[A-Z]+(?:S|ED|ING|ION|IONS|ER|ERS|LY|AL|ITY|MENT|MENTS)$")
_CAMEL_RE = re.compile(r"^[A-Za-z][a-z0-9]*[A-Z][A-Za-z0-9]*$")
_CAP_RE = re.compile(r"^[A-Z][a-z0-9][a-z0-9+#&\-'’]*$")


# [text](url) as written by scraper/jd.py (text may hold backslash escapes).
_LINK_RE = re.compile(r"(?<!\\)!?\[((?:\\.|[^\]\\\n])*)\]\([^)\s]*\)")
_SECTION_NOT_COMPANY_RE = re.compile(
    r"\b(?:role|team|you|your|position|job|opportunit|work|responsibilit|qualification|"
    r"internship|requirement|benefit|compensation)", re.I)
_SENTENCE_RE = re.compile(r"[^.!?]+(?:[.!?]+|$)")

# Tools recognised whatever their case or position (display -> other spellings).
KNOWN_TOOLS: dict[str, tuple[str, ...]] = {
    "Python": (), "C++": (), "C#": (), "MATLAB": (), "Simulink": (), "LabVIEW": (),
    "JMP": (), "Minitab": (), "SolidWorks": ("Solid Works",), "AutoCAD": (), "CATIA": (),
    "Creo": (), "Abaqus": (), "ANSYS": (), "Icepak": (), "FloTHERM": (), "COMSOL": (),
    "OpenFOAM": (), "STAR-CCM+": ("Star CCM+", "STARCCM+"), "Sentaurus": (), "Silvaco": (),
    "KLayout": (), "Lumerical": (), "Zemax": (), "HFSS": (), "SPICE": (), "HSPICE": (),
    "Verilog": (), "VHDL": (), "SQL": (), "Tableau": (), "Excel": (), "Linux": (),
    "PyTorch": (), "TensorFlow": (), "Mathematica": (), "SPSS": (),
}
# Ordinary words in another case ("excel at", "spice"): match only as written.
CASE_SENSITIVE_TOOLS = frozenset({"Excel", "Creo", "SPICE"})


def _tool_pattern(name: str, aliases: tuple[str, ...]) -> re.Pattern:
    alts = []
    for spelling in (name, *aliases):
        parts = [re.escape(x) for x in re.split(r"[\s\-]+", spelling) if x]
        alts.append(r"[\s\-]*".join(parts))
    flags = 0 if name in CASE_SENSITIVE_TOOLS else re.IGNORECASE
    return re.compile(rf"(?<![A-Za-z0-9+#])(?:{'|'.join(alts)})(?![A-Za-z0-9+#])", flags)


_KNOWN = {name: _tool_pattern(name, aliases) for name, aliases in KNOWN_TOOLS.items()}
_KNOWN_BY_KEY = {re.sub(r"[\s\-]+", "", alias.lower()): name
                 for name, aliases in KNOWN_TOOLS.items() for alias in (name, *aliases)}


def _common_words() -> frozenset[str]:
    words = set(_COMMON.split()) | set(_MONTHS.split()) | set(_DAYS.split())
    return frozenset(words)


_STOP = _common_words()


@lru_cache(maxsize=8)
def _rules(path: str, mtime: float) -> Rules:
    return load_rules(path)


def _load(filters_path: str | Path | None) -> Rules:
    path = Path(filters_path) if filters_path else DEFAULT_FILTERS
    return _rules(str(path), path.stat().st_mtime)


def _key(text: str) -> str:
    return re.sub(r"[\s\-]+", " ", text.strip().lower())


_SUFFIXES = ("ations", "ation", "ings", "ing", "ies", "ied", "es", "ed", "s", "y", "e")


def _stem(word: str) -> str:
    """Crude suffix stripping, kept only when 4+ letters remain."""
    w = word.lower()
    if not w.isalpha():
        return w
    for suffix in _SUFFIXES:
        if w.endswith(suffix) and len(w) - len(suffix) >= 4:
            return w[:-len(suffix)]
    return w


def _stem_key(term: str) -> str:
    words = _key(term).split(" ")
    return " ".join(words[:-1] + [_stem(words[-1])])


def _role_cv_pattern(term: str) -> re.Pattern:
    """The role term with any ending on its last word's stem (see docstring)."""
    words = _key(term).split(" ")
    last = words[-1]
    stem = _stem(last)
    if stem.isalpha() and len(stem) >= 4:
        tail = re.escape(stem) + "[A-Za-z]*"
    else:
        tail = re.escape(last) + "s?"
    body = r"[\s\-]+".join([re.escape(w) for w in words[:-1]] + [tail])
    return re.compile(rf"(?<![A-Za-z0-9]){body}(?![A-Za-z0-9])", re.IGNORECASE)


def _role_matcher(rules: Rules) -> tuple[Matcher, dict[str, str]]:
    canon: dict[str, str] = {}
    for matcher in rules.groups.values():
        for term in matcher.terms:
            canon.setdefault(_key(term), term)
    return Matcher(canon.values()), canon


def _role_terms(jd: str, matcher: Matcher, canon: dict[str, str]) -> list[str]:
    """Role-group terms in JD order, one per stem."""
    found: dict[str, str] = {}
    for start, _end, text in matcher.spans(jd):
        key = _key(text)
        term = canon.get(key)
        if term is None or _stem_key(key) in found:
            continue
        if key in ("package", "packages") and _PACKAGE_NOISE_RE.search(jd[max(0, start - 40):start]):
            continue
        found[_stem_key(key)] = text.upper() if text.isupper() and len(text) > 1 else term
    return list(found.values())


def _blank(text: str, matcher: Matcher) -> str:
    """Role-term matches replaced by "|" (same length), for the tool pass."""
    chars = list(text)
    for start, end, _t in matcher.spans(text):
        chars[start:end] = "|" * (end - start)
    return "".join(chars)


def _place_matchers(rules: Rules) -> list[Matcher]:
    return [m for m in (rules.state_names, rules.non_us_names, rules.non_us_cities,
                        rules.us_cities, rules.us_markers) if m is not None]


def _is_place(phrase: str, rules: Rules, places: list[Matcher]) -> bool:
    """A place, or a phrase naming one ("California Fair Chance Act")."""
    if phrase.upper() in rules.state_codes and phrase.isupper():
        return True
    return any(m.regex is not None and m.regex.search(phrase) for m in places)


def _kind(token: str) -> str | None:
    letters = [c for c in token if c.isalpha()]
    if not letters:
        return None
    if not any(c.islower() for c in letters):
        if _SHOUTED_WORD_RE.match(token):            # "CREATES", "REQUIREMENTS"
            return None
        return "acronym" if sum(c.isupper() for c in letters) >= 2 else None
    if any(part[:1].islower() for part in re.split(r"[\-'’]", token)[1:]):
        return None                                  # "Chemical-to", "Cross-functional"
    if _CAP_RE.match(token):
        return "cap"
    if _CAMEL_RE.match(token):
        return "camel"
    return None


def _line_candidates(line: str) -> list[tuple[str, bool, bool, int]]:
    """(run, only acronyms/CamelCase count, run starts a sentence, position) for
    each run of capitalized tokens separated by single spaces."""
    stripped = line.strip()
    letters = [c for c in stripped if c.isalpha()]
    if not letters:
        return []
    heading = _is_heading(stripped)
    shouting = len(stripped.split()) >= 3 and sum(c.isupper() for c in letters) / len(letters) > 0.8
    if shouting:
        return []
    label_end = -1
    m = _LABEL_RE.match(line)
    if m and len(m.group(1).split()) <= 6:
        label_end = m.end()
    runs: list[list[tuple[str, str, int]]] = []
    current: list[tuple[str, str, int]] = []
    prev_end = None
    for tm in _TOKEN_RE.finditer(line):
        token = tm.group(0)
        kind = _kind(token)
        gap = line[prev_end:tm.start()] if prev_end is not None else ""
        joined = prev_end is not None and gap in (" ", "")
        if kind is None or not joined:
            if current:
                runs.append(current)
            current = []
        if kind is not None:
            current.append((token, kind, tm.start()))
        prev_end = tm.end()
    if current:
        runs.append(current)
    out = []
    for run in runs:
        pos = run[0][2]
        only_strong = heading or pos < label_end
        before = _LEAD_RE.sub("", line[:pos])
        at_start = not before or before[-1] in ".!?:;"
        out.append((" ".join(t for t, _k, _p in run), only_strong, at_start, pos))
    return out


def _is_heading(stripped: str) -> bool:
    return stripped.startswith("#") or (len(stripped) > 4 and stripped.startswith("**")
                                        and stripped.endswith("**"))


def _trim(words: list[str], stop: frozenset[str]) -> list[str]:
    while words and words[0].lower() in stop:
        words = words[1:]
    while words and words[-1].lower() in stop:
        words = words[:-1]
    return words


def _company_patterns(company: str | None) -> list[re.Pattern]:
    """Regexes that find the company in a sentence: its full name (any case),
    its first word as written (4+ letters) and its initials ("ADI")."""
    name = re.sub(r"\(.*?\)", " ", company or "")
    words = [w for w in _TOKEN_RE.findall(name)
             if w.lower() not in ("inc", "llc", "corp", "corporation", "co", "ltd", "the")]
    if not words:
        return []
    pats = [re.compile(r"(?<![A-Za-z0-9])" + r"[\s\-]+".join(map(re.escape, words))
                       + r"(?![A-Za-z0-9])", re.IGNORECASE)]
    if len(words) >= 2:
        if len(words[0]) >= 4:
            pats.append(re.compile(rf"(?<![A-Za-z0-9]){re.escape(words[0])}(?![A-Za-z0-9])"))
        initials = "".join(w[0] for w in words).upper()
        pats.append(re.compile(rf"(?<![A-Za-z0-9]){initials}I?(?![A-Za-z0-9])"))
    return pats


def _tool_terms(jd: str, rules: Rules, company: str | None,
                role_keys: set[str]) -> list[tuple[str, re.Pattern | None]]:
    """[(term, its CV pattern or None for the generic match)] in JD order."""
    company_words = [w.lower() for w in _TOKEN_RE.findall(re.sub(r"\(.*?\)", " ", company or ""))]
    names = set(_TOKEN_RE.findall((company or "").lower()))
    if len(company_words) >= 2:                      # "Analog Devices" -> AD, ADI (ticker-like)
        initials = "".join(w[0] for w in company_words)
        names |= {initials, initials + "i"}
    stop = _STOP | frozenset(names)
    places = _place_matchers(rules)
    ab = Matcher([t for m in rules.groups.values() for t in m.terms])
    company_pats = _company_patterns(company)
    found: dict[str, tuple[str, re.Pattern | None]] = {}

    def add(term: str, known: str | None = None) -> None:
        if known:
            key = _key(known)
            if key not in found and key not in role_keys:
                found[key] = (known, _KNOWN[known])
            return
        key = _key(term)
        if not term or key in found or key in role_keys or key in stop:
            return
        tool = _KNOWN_BY_KEY.get(key.replace(" ", ""))
        if tool:                                     # "Solid Works" -> SolidWorks
            add(tool, tool)
            return
        if ab.regex is not None and ab.regex.fullmatch(term):
            return
        if _is_place(term, rules, places):
            return
        found[key] = (term, None)

    def add_single(word: str, kind: str | None) -> None:
        tool = _KNOWN_BY_KEY.get(word.lower())
        if tool:
            add(tool, tool)
        elif kind in ("acronym", "camel") and len(word) >= 2:
            add(word)

    in_about = False
    for line in jd.split("\n"):
        stripped = line.strip(" \t")
        if _is_heading(stripped):
            title = stripped.strip("#* \t").lower()
            in_about = title.startswith("about") and not _SECTION_NOT_COMPANY_RE.search(title)
        company_spans = [(m.start(), m.end()) for m in _SENTENCE_RE.finditer(line)
                         if any(p.search(m.group(0)) for p in company_pats)]
        events: list[tuple[int, int, Any]] = []
        for name, pattern in _KNOWN.items():
            for m in pattern.finditer(line):
                events.append((m.start(), 1, name))
        for cand in _line_candidates(line):
            events.append((cand[3], 0, cand))
        for _pos, _order, event in sorted(events, key=lambda e: (e[0], e[1])):
            if isinstance(event, str):
                add(event, event)
                continue
            phrase, only_strong, at_start, pos = event
            no_phrases = in_about or any(a <= pos < b for a, b in company_spans)
            words = phrase.split(" ")
            # "Run CFD", "Use JMP": a sentence-initial verb is not part of the term.
            if (at_start and len(words) >= 2 and _kind(words[0]) == "cap"
                    and all(_kind(w) in ("acronym", "camel") for w in words[1:])):
                words = words[1:]
            # Split the run at stop words; each piece is a candidate.
            piece: list[str] = []
            pieces: list[list[str]] = []
            for w in words:
                if w.lower() in stop or (w.isupper() and (w in _ACRONYM_STOP or
                                                          _ACRONYM_SKIP_RE.match(w))):
                    if piece:
                        pieces.append(piece)
                    piece = []
                else:
                    piece.append(w)
            if piece:
                pieces.append(piece)
            for piece in pieces:
                piece = _trim(piece, stop)
                if not piece:
                    continue
                kinds = [_kind(w) for w in piece]
                if (2 <= len(piece) <= MAX_PHRASE_WORDS and not only_strong and not no_phrases
                        and not all(k == "acronym" for k in kinds)):
                    add(" ".join(piece))
                for w, k in zip(piece, kinds):   # parts: acronyms, CamelCase, known tools
                    add_single(w, k)
        if len(found) >= MAX_TOOL_TERMS:
            break
    return list(found.values())[:MAX_TOOL_TERMS]


def _in_cv(term: str, cv: str) -> bool:
    if term.isupper() and 2 <= len(term) <= 3:
        return re.search(rf"(?<![A-Za-z0-9]){re.escape(term)}s?(?![A-Za-z0-9])", cv) is not None
    return Matcher([term]).search(cv)


def keyword_match(jd_markdown: str | None, cv_text: str | None,
                  filters_path: str | Path | None = None, *,
                  company: str | None = None) -> dict[str, list[str]]:
    """{"in_cv": [...], "missing": [...]} (see the module docstring). Without
    CV text (unreadable file) or JD text, both lists are empty. Never raises."""
    result: dict[str, list[str]] = {"in_cv": [], "missing": []}
    if not jd_markdown or not cv_text or not str(cv_text).strip():
        return result
    try:
        from scraper.jd import unescape_markdown     # lazy: keeps the reader process light
        rules = _load(filters_path)
        md = _norm(_tidy(str(jd_markdown)))
        role_text = unescape_markdown(_URL_RE.sub(" ", _LINK_RE.sub(r"\1", md)))
        tool_text = unescape_markdown(_URL_RE.sub(" ", _LINK_RE.sub(" ", md)))
        tool_text = _POSSESSIVE_RE.sub("", tool_text)   # "Micron's People" -> "Micron People"
        cv = _norm(_tidy(str(cv_text)))
        matcher, canon = _role_matcher(rules)
        role = _role_terms(role_text, matcher, canon)
        role_keys = {_key(t) for t in role} | {_key(t) for t in canon}
        tools = _tool_terms(_blank(tool_text, matcher), rules, company, role_keys)
        for term in role:
            hit = _role_cv_pattern(term).search(cv) is not None
            result["in_cv" if hit else "missing"].append(term)
        for term, pattern in tools:
            hit = pattern.search(cv) is not None if pattern else _in_cv(term, cv)
            result["in_cv" if hit else "missing"].append(term)
    except Exception as exc:   # advisory only
        log.warning("keyword match failed: %s", exc)
        return {"in_cv": [], "missing": []}
    return result


__all__ = ["extract_text", "extract_text_with_timeout", "keyword_match", "KNOWN_TOOLS",
           "MAX_TOOL_TERMS", "MAX_CHARS"]
