"""CV text extraction and the JD-CV keyword match (TRACKER_SPEC.md section 5.2).

    extract_text(path) -> (text | None, note)
    keyword_match(jd_markdown, cv_text, filters_path=None, *, company=None)
        -> {"in_cv": [...], "missing": [...]}

Everything runs locally; nothing is sent anywhere. Both functions are
advisory: they never raise on bad input, so they can never block a save.

extract_text reads .pdf (pypdf), .docx (python-docx, else mammoth) and
.txt/.md (UTF-8, else Windows-1252, else Latin-1). Other types (.doc, .rtf,
.odt, ...) and unreadable files give (None, "<why> - keyword match skipped").
On success the note is "".

keyword_match collects two kinds of JD terms:
1. role-group terms: every `role_groups.*.include` term of config/filters.yaml
   found in the JD, with classify.py's matching (case-insensitive, word
   boundaries, a space or hyphen matches any run of spaces/hyphens). The
   longest term wins where terms overlap ("thin films" over "thin film").
   "package" right after benefits/compensation/relocation/... is ignored.
2. tool and technique terms: acronyms ("COMSOL", "SEM", "FIB", "PFMEA"),
   CamelCase names ("SolidWorks", "LabVIEW") and runs of two to four
   capitalized words ("Ansys Fluent"), after removing common job-ad words,
   months, weekdays, US states, the filters.yaml place names and the company's
   own name (and its initials, e.g. "ADI"). Text matched by a role-group
   term is not looked at again ("3D IC" gives no "IC"). Markdown link texts are skipped
   (names, sites, tickers); so is a sentence-initial verb before an acronym
   ("Use JMP" -> "JMP"). An acronym inside a phrase also counts on its own
   ("Ansys CFX" and "CFX"). Title-case labels ("Root Cause:"),
   headings and ALL-CAPS lines only contribute acronyms. Role-group terms are
   not repeated here. At most MAX_TOOL_TERMS tool terms.
A term is "in the CV" when the CV text contains it with the same matching
(short tool acronyms of 2-3 letters are matched case-sensitively, so "SEM"
is not found in "sem"; role-group terms are case-insensitive and tolerate a
plural/singular "s").
Order: role-group terms, then tool terms, each in order of first appearance
in the JD. Deterministic for the same input.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

from scraper.classify import DEFAULT_FILTERS, Matcher, Rules, _norm, load_rules

log = logging.getLogger(__name__)

MAX_BYTES = 25 * 1024 * 1024        # uploads are capped at 20 MB; this is a backstop
MAX_PDF_PAGES = 60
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
        text = _tidy(text)
        if not text.strip():
            what = "this PDF (scanned image?)" if ext == ".pdf" else "this file"
            return None, f"no text found in {what} - {SKIPPED}"
        return text, ""
    except Exception as exc:  # anything at all: advisory feature, never fail the save
        log.info("CV text extraction failed for %s: %s", path, exc)
        return None, f"couldn't read the CV ({type(exc).__name__}) - {SKIPPED}"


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
        parts = []
        for page in reader.pages[:MAX_PDF_PAGES]:
            try:
                parts.append(page.extract_text() or "")
            except Exception as exc:          # one bad page: keep the rest
                log.info("PDF page skipped in %s: %s", path, exc)
        return "\n".join(parts), ""
    except Exception as exc:
        return None, f"couldn't read the PDF ({type(exc).__name__}) - {SKIPPED}"


def _docx(path: Path) -> tuple[str | None, str]:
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
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1")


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
# Common words of job ads: never a tool or technique on their own.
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
# [text](url): link texts are mostly names, sites and tickers, not skills.
_MD_LINK_RE = re.compile(r"!?\[[^\]\n]*\]\([^)\n]*\)")
_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9+#&]*(?:[\-'’][A-Za-z0-9+#&]+)*")
_LEAD_RE = re.compile(r"[\s*_#>\-+]+$|^[\s*_#>\-+\d.)]+$")
_LABEL_RE = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?([^:\n]{1,60}):")
_POSSESSIVE_RE = re.compile(r"(?<=[A-Za-z])['’][sS]\b")
# An all-caps English word rather than an acronym: 7+ letters with a word ending.
_SHOUTED_WORD_RE = re.compile(r"^(?=[A-Z]{7,}$)[A-Z]+(?:S|ED|ING|ION|IONS|ER|ERS|LY|AL|ITY|MENT|MENTS)$")
_CAMEL_RE = re.compile(r"^[A-Za-z][a-z0-9]*[A-Z][A-Za-z0-9]*$")
_CAP_RE = re.compile(r"^[A-Z][a-z0-9][a-z0-9+#&\-'’]*$")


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


def _role_terms(jd: str, rules: Rules) -> tuple[list[str], str]:
    """(terms found, the JD with those matches blanked out for the tool pass)."""
    canon: dict[str, str] = {}
    for matcher in rules.groups.values():
        for term in matcher.terms:
            canon.setdefault(_key(term), term)
    matcher = Matcher(canon.values())
    found: dict[str, str] = {}
    spans = matcher.spans(jd)
    blanked = list(jd)
    for start, end, text in spans:
        blanked[start:end] = "|" * (end - start)       # same length: positions stay valid
    blanked_jd = "".join(blanked)
    for start, _end, text in spans:
        key = _key(text)
        term = canon.get(key)
        if term is None or key in found:
            continue
        if key in ("package", "packages") and _PACKAGE_NOISE_RE.search(jd[max(0, start - 40):start]):
            continue
        found[key] = text.upper() if text.isupper() and len(text) > 1 else term
    return list(found.values()), blanked_jd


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


def _clean_jd(jd: str) -> list[str]:
    jd = _norm(jd)
    jd = _MD_LINK_RE.sub(" ", jd)
    jd = _URL_RE.sub(" ", jd)
    jd = jd.replace("&lt;", "<").replace("&amp;", "&")
    jd = _POSSESSIVE_RE.sub("", jd)                  # "Micron's People" -> "Micron People"
    return jd.split("\n")


def _line_candidates(line: str) -> list[tuple[str, bool, bool]]:
    """(run, only acronyms/CamelCase count, run starts a sentence) for each run
    of capitalized tokens separated by single spaces."""
    stripped = line.strip()
    letters = [c for c in stripped if c.isalpha()]
    if not letters:
        return []
    heading = stripped.startswith("#") or (stripped.startswith("**") and stripped.endswith("**"))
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
        only_strong = heading or run[0][2] < label_end
        before = _LEAD_RE.sub("", line[:run[0][2]])
        at_start = not before or before[-1] in ".!?:;"
        out.append((" ".join(t for t, _k, _p in run), only_strong, at_start))
    return out


def _trim(words: list[str], stop: frozenset[str]) -> list[str]:
    while words and words[0].lower() in stop:
        words = words[1:]
    while words and words[-1].lower() in stop:
        words = words[:-1]
    return words


def _tool_terms(jd: str, rules: Rules, company: str | None, role_keys: set[str]) -> list[str]:
    company_words = [w.lower() for w in _TOKEN_RE.findall(re.sub(r"\(.*?\)", " ", company or ""))]
    names = set(_TOKEN_RE.findall((company or "").lower()))
    if len(company_words) >= 2:                      # "Analog Devices" -> AD, ADI (ticker-like)
        initials = "".join(w[0] for w in company_words)
        names |= {initials, initials + "i"}
    stop = _STOP | frozenset(names)
    places = _place_matchers(rules)
    ab = Matcher([t for m in rules.groups.values() for t in m.terms])
    found: dict[str, str] = {}

    def add(term: str) -> None:
        key = _key(term)
        if not term or key in found or key in role_keys or key in stop:
            return
        if ab.regex is not None and ab.regex.fullmatch(term):
            return
        if _is_place(term, rules, places):
            return
        found[key] = term

    for line in _clean_jd(jd):
        for phrase, only_strong, at_start in _line_candidates(line):
            words = phrase.split(" ")
            # "Run CFD", "Use JMP": a sentence-initial verb is not part of the term.
            if (at_start and len(words) >= 2 and _kind(words[0]) == "cap"
                    and all(_kind(w) in ("acronym", "camel") for w in words[1:])):
                words = words[1:]
            # Split the run at stop words / places; each piece is a candidate.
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
                if (2 <= len(piece) <= MAX_PHRASE_WORDS and not only_strong
                        and not all(k == "acronym" for k in kinds)):
                    add(" ".join(piece))
                    # "COMSOL Multiphysics": the acronym alone is a term too
                    for w, k in zip(piece, kinds):
                        if k == "acronym":
                            add(w)
                    continue
                for w, k in zip(piece, kinds):   # single tokens: acronyms and CamelCase only
                    if k in ("acronym", "camel") and len(w) >= 2:
                        add(w)
        if len(found) >= MAX_TOOL_TERMS:
            break
    return list(found.values())[:MAX_TOOL_TERMS]


def _in_cv(term: str, cv: str, role_term: bool) -> bool:
    if not role_term and term.isupper() and 2 <= len(term) <= 3:
        return re.search(rf"(?<![A-Za-z0-9]){re.escape(term)}s?(?![A-Za-z0-9])", cv) is not None
    variants = [term]
    if role_term:
        variants += [term[:-1]] if term.lower().endswith("s") and len(term) > 3 else [term + "s"]
    return Matcher(variants).search(cv)


def keyword_match(jd_markdown: str | None, cv_text: str | None,
                  filters_path: str | Path | None = None, *,
                  company: str | None = None) -> dict[str, list[str]]:
    """{"in_cv": [...], "missing": [...]} (see the module docstring). Without
    CV text (unreadable file) or JD text, both lists are empty. Never raises."""
    result: dict[str, list[str]] = {"in_cv": [], "missing": []}
    if not jd_markdown or not cv_text or not str(cv_text).strip():
        return result
    try:
        rules = _load(filters_path)
        jd = _norm(_tidy(str(jd_markdown)))
        cv = _norm(_tidy(str(cv_text)))
        role, rest = _role_terms(jd, rules)
        tools = _tool_terms(rest, rules, company, {_key(t) for t in role})
        for term in role:
            result["in_cv" if _in_cv(term, cv, True) else "missing"].append(term)
        for term in tools:
            result["in_cv" if _in_cv(term, cv, False) else "missing"].append(term)
    except Exception as exc:   # advisory only
        log.warning("keyword match failed: %s", exc)
        return {"in_cv": [], "missing": []}
    return result


__all__ = ["extract_text", "keyword_match", "MAX_TOOL_TERMS"]
