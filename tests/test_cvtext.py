"""apptracker/cvtext.py: CV text extraction and the JD-CV keyword match
(TRACKER_SPEC.md 5.2, 12). Only generated sample CVs; no real files."""
import json
import sys
from pathlib import Path

import pytest

from apptracker import cvtext
from scraper import jd

FIX = Path(__file__).parent / "fixtures"

CV_LINES = [
    "Jane Q. Sample - Thermal engineer",
    "Skills: Ansys Fluent, COMSOL, MATLAB, heat transfer, CFD, warpage simulation",
    "Lab: SEM imaging, wafer-level packaging, solder reflow",
]

SAMPLE_JD = """## Thermal Engineer - Advanced Packaging (Boise, ID)

**About Micron Technology**

Micron Technology, Inc. is hiring in January 2027. Learn more on [LinkedIn](https://www.linkedin.com/company/micron).

**Responsibilities:**

- Run CFD simulations with Ansys Fluent and Ansys Icepak; build COMSOL Multiphysics models of heat transfer in 2.5D and 3D IC packages.
- Characterize thermo-mechanical warpage and solder joints with SEM, FIB and TEM cross-sections.
- Root Cause Analysis: lead 8D and FMEA reviews. Use JMP for SPC.
- Work with OSAT partners in Taiwan and Singapore.

**Qualifications:**

- MS or PhD in Mechanical Engineering. Experience with LabVIEW or MATLAB a plus.
- Our benefits package includes PTO and a 401K. Equal Opportunity Employer (EEO).

QUALIFICATIONS AND REQUIREMENTS FOR THE ROLE
"""

EXPECTED = {
    "in_cv": ["thermal", "packaging", "CFD", "heat transfer", "warpage", "solder",
              "Ansys Fluent", "ANSYS", "COMSOL", "SEM", "MATLAB"],
    "missing": ["multiphysics", "2.5D", "3D IC", "thermo-mechanical", "OSAT",
                "Ansys Icepak", "Icepak", "FIB", "TEM", "FMEA", "JMP", "SPC", "LabVIEW"],
}


# ---------------------------------------------------------------- sample files

def make_pdf(path: Path, lines: list[str]) -> Path:
    """A minimal valid one-page PDF with Helvetica text (no extra libraries)."""
    def esc(s):
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    ops = ["BT", "/F1 11 Tf", "14 TL", "72 720 Td"]
    for line in lines:
        ops += [f"({esc(line)}) Tj", "T*"]
    ops.append("ET")
    stream = "\n".join(ops).encode("latin-1")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    path.write_bytes(bytes(out))
    return path


def make_docx(path: Path, lines: list[str], table_cell: str | None = None) -> Path:
    import docx
    doc = docx.Document()
    for line in lines:
        doc.add_paragraph(line)
    if table_cell:
        doc.add_table(rows=1, cols=1).cell(0, 0).text = table_cell
    doc.save(str(path))
    return path


# ---------------------------------------------------------------- extract_text

def test_pdf(tmp_path):
    text, note = cvtext.extract_text(make_pdf(tmp_path / "cv.pdf", CV_LINES))
    assert note == ""
    for line in CV_LINES:
        assert line in text


def test_docx_with_table(tmp_path):
    path = make_docx(tmp_path / "CV v3.docx", CV_LINES, table_cell="Tools: Abaqus")
    text, note = cvtext.extract_text(path)
    assert note == ""
    assert all(line in text for line in CV_LINES) and "Tools: Abaqus" in text


def test_docx_falls_back_to_mammoth(tmp_path, monkeypatch):
    pytest.importorskip("mammoth")
    path = make_docx(tmp_path / "cv.docx", CV_LINES)
    monkeypatch.setitem(sys.modules, "docx", None)        # python-docx "not installed"
    text, note = cvtext.extract_text(path)
    assert note == "" and "Ansys Fluent, COMSOL" in text


@pytest.mark.parametrize("name,data", [
    ("cv.txt", "Ansys Fluent – COMSOL\nﬁnite elements".encode("utf-8")),
    ("cv.md", b"\xef\xbb\xbf# CV\nAnsys Fluent \x96 COMSOL"),           # BOM + cp1252 dash
    ("cv.TXT", "Ansys Fluent \u2013 COMSOL".encode("cp1252")),
])
def test_plain_text_encodings(tmp_path, name, data):
    (tmp_path / name).write_bytes(data)
    text, note = cvtext.extract_text(tmp_path / name)
    assert note == "" and "Ansys Fluent" in text and "COMSOL" in text
    assert "\ufeff" not in text


def test_ligatures_and_control_chars_are_cleaned(tmp_path):
    (tmp_path / "cv.txt").write_bytes("ﬁnite\x00 element\x1b".encode("utf-8"))
    text, _ = cvtext.extract_text(tmp_path / "cv.txt")
    assert "finite" in text and "\x00" not in text and "\x1b" not in text


@pytest.mark.parametrize("ext", [".doc", ".rtf", ".odt", ".pages", ""])
def test_unsupported_types_are_skipped_with_a_note(tmp_path, ext):
    path = tmp_path / f"cv{ext}"
    path.write_bytes(b"{\\rtf1 hello}")
    text, note = cvtext.extract_text(path)
    assert text is None
    assert note.startswith("can't read ") and note.endswith("keyword match skipped")
    if ext:
        assert ext in note


@pytest.mark.parametrize("name,data", [
    ("bad.pdf", b"%PDF-1.4\nthis is not really a pdf"),
    ("bad.docx", b"PK\x03\x04 broken zip"),
    ("empty.pdf", b""),
    ("random.docx", bytes(range(256)) * 4),
])
def test_broken_files_never_raise(tmp_path, name, data):
    (tmp_path / name).write_bytes(data)
    text, note = cvtext.extract_text(tmp_path / name)
    assert text is None and "keyword match skipped" in note


def test_pdf_without_text(tmp_path):
    text, note = cvtext.extract_text(make_pdf(tmp_path / "scan.pdf", []))
    assert text is None and "no text found" in note


def test_encrypted_pdf(tmp_path):
    from pypdf import PdfReader, PdfWriter
    src = make_pdf(tmp_path / "plain.pdf", CV_LINES)
    writer = PdfWriter()
    writer.append(PdfReader(str(src)))
    writer.encrypt(user_password="secret", algorithm="RC4-128")
    with open(tmp_path / "locked.pdf", "wb") as fh:
        writer.write(fh)
    text, note = cvtext.extract_text(tmp_path / "locked.pdf")
    assert text is None and "keyword match skipped" in note


def test_missing_file_and_bad_argument(tmp_path):
    assert cvtext.extract_text(tmp_path / "nope.pdf")[0] is None
    text, note = cvtext.extract_text(None)
    assert text is None and "keyword match skipped" in note


# ---------------------------------------------------------------- keyword_match

def test_sample_jd_and_pdf_cv(tmp_path):
    cv, note = cvtext.extract_text(make_pdf(tmp_path / "cv.pdf", CV_LINES))
    assert note == ""
    assert cvtext.keyword_match(SAMPLE_JD, cv, company="Micron") == EXPECTED


def test_sample_jd_and_docx_cv_same_result(tmp_path):
    cv, _ = cvtext.extract_text(make_docx(tmp_path / "cv.docx", CV_LINES))
    assert cvtext.keyword_match(SAMPLE_JD, cv, company="Micron") == EXPECTED


def test_deterministic():
    cv = "\n".join(CV_LINES)
    runs = [cvtext.keyword_match(SAMPLE_JD, cv, company="Micron") for _ in range(3)]
    assert runs[0] == runs[1] == runs[2]


def test_noise_is_filtered():
    result = cvtext.keyword_match(SAMPLE_JD, "nothing relevant", company="Micron")
    chips = result["in_cv"] + result["missing"]
    assert result["in_cv"] == []
    for noise in ("Micron", "Micron Technology", "January", "LinkedIn", "Boise", "ID", "Taiwan",
                  "Singapore", "PTO", "EEO", "MS", "PhD", "Equal Opportunity Employer",
                  "Root Cause Analysis", "Responsibilities", "QUALIFICATIONS", "Run CFD",
                  "Use JMP", "IC", "package", "Mechanical Engineering", "COMSOL Multiphysics"):
        assert noise not in chips, noise


def test_role_terms_case_insensitive_with_plural_and_hyphen():
    jd_text = "Develop thin films and Thin-Film stacks for CMP and etch."
    result = cvtext.keyword_match(jd_text, "Built thin film processes; cmp; Etching")
    # "thin films"/"Thin-Film" share a stem: one chip; CV "Etching" satisfies "etch"
    assert result == {"in_cv": ["thin films", "CMP", "etch"], "missing": []}


def test_short_tool_acronyms_are_case_sensitive_in_cv():
    jd_text = "You will use the FIB and SEM tools and Abaqus FEA."
    assert cvtext.keyword_match(jd_text, "fib sem FEA") == {
        "in_cv": ["FEA"], "missing": ["FIB", "SEM", "Abaqus FEA", "Abaqus"]}


def test_company_initials_and_link_texts(tmp_path):
    md = jd.html_to_markdown(json.loads((FIX / "jd_workday_detail.json").read_text(
        encoding="utf-8"))["jobPostingInfo"]["jobDescription"])
    result = cvtext.keyword_match(md, "SolidWorks, ANSYS, packaging, DOE", company="Analog Devices")
    assert result == {"in_cv": ["packaging", "SolidWorks", "ANSYS", "DOE"],
                      "missing": ["reliability", "yield", "OSAT", "assembly", "CAD", "PFMEA",
                                  "SPC", "RCA"]}
    # no ticker, link text or business unit ("...at the Intelligent Edge. ADI combines...")


def test_custom_filters_file(tmp_path):
    src = Path(cvtext.DEFAULT_FILTERS).read_text(encoding="utf-8")
    custom = src.replace("include: [thermal,", "include: [zymurgy, thermal,", 1)
    assert custom != src
    path = tmp_path / "filters.yaml"
    path.write_text(custom, encoding="utf-8")
    result = cvtext.keyword_match("Zymurgy and thermal work.", "thermal", filters_path=path)
    assert result == {"in_cv": ["thermal"], "missing": ["zymurgy"]}


@pytest.mark.parametrize("jd_text,cv_text", [
    (SAMPLE_JD, None), (SAMPLE_JD, ""), (SAMPLE_JD, "   "), (None, "cv"), ("", "cv"),
])
def test_no_cv_text_or_no_jd_gives_empty_lists(jd_text, cv_text):
    assert cvtext.keyword_match(jd_text, cv_text) == {"in_cv": [], "missing": []}


def test_bad_filters_path_never_raises(tmp_path):
    assert cvtext.keyword_match(SAMPLE_JD, "cv", filters_path=tmp_path / "missing.yaml") == \
        {"in_cv": [], "missing": []}


def test_tool_terms_are_capped():
    jd_text = ", ".join(f"Tool{chr(65 + i // 26)}{chr(65 + i % 26)}X" for i in range(80))
    result = cvtext.keyword_match(jd_text, "cv")
    assert len(result["missing"]) == cvtext.MAX_TOOL_TERMS
    assert result["missing"][:2] == ["ToolAAX", "ToolABX"]


def test_long_title_case_runs_are_not_phrases():
    jd_text = "Join Our Amazing World Class Team Of Builders today, using Ansys Fluent."
    assert cvtext.keyword_match(jd_text, "cv")["missing"] == ["Ansys Fluent", "ANSYS"]


def test_live_noise_rules():
    """Noise seen on live JDs (2026-12-22): shouted words, possessives, lower-case
    hyphen parts, place names inside phrases."""
    jd_text = ("MICRON CREATES value. Micron\u2019s People use PECVD and SIMS. "
               "Hires from Mitsubishi Chemical-to engineers. Covered by the California Fair Chance Act "
               "in the Bay Area. We use ANSYS and COMSOL.")
    result = cvtext.keyword_match(jd_text, "cv", company="Micron")
    assert result["missing"] == ["PECVD", "SIMS", "ANSYS", "COMSOL"]



# ---------------------------------------------------------------- review fixes (T2)

@pytest.mark.parametrize("jd_term,cv_text,hit", [
    ("package", "IC packaging engineer", True),
    ("package", "designed packages", True),
    ("packaging", "package design", True),
    ("assembly", "die assemblies and assembled modules", True),
    ("etch", "dry etching", True),
    ("metrology", "metrologist", True),
    ("thin film", "thin-films lab", True),
    ("yield", "yields", True),
    ("GaN", "gang of four", False),            # 3-letter terms: only an "s" plural
    ("GaN", "GaNs", True),
    ("etch", "sketch", False),
    ("reliability", "reliable", False),
])
def test_role_terms_match_forms_of_the_same_stem(jd_term, cv_text, hit):
    result = cvtext.keyword_match(f"We need {jd_term} experience.", cv_text)
    assert (result["in_cv"] != []) is hit, result


def test_known_tools_any_case_and_spelling():
    jd_text = ("Scripting in python or Matlab, C++ and C# a plus. Solid Works and minitab. "
               "You excel at Excel. Use JMP.")
    result = cvtext.keyword_match(jd_text, "PYTHON, matlab, SolidWorks, excel")
    assert result == {"in_cv": ["Python", "MATLAB", "SolidWorks"],
                      "missing": ["C++", "C#", "Minitab", "Excel", "JMP"]}


def test_company_sentences_and_about_sections_give_no_phrases():
    jd_text = ("**About Analog Devices**\n\nWe lead Precision Signal Chains everywhere.\n\n"
               "**About the Role**\n\nRun Ansys Fluent models. ADI drives the Intelligent Edge "
               "with SPC. Analog Devices builds Edge Computing Platforms.\n")
    result = cvtext.keyword_match(jd_text, "cv", company="Analog Devices")
    assert result["missing"] == ["Ansys Fluent", "ANSYS", "SPC"]


def test_jd_backslash_escapes_are_removed_first():
    md = jd.html_to_markdown("<p>Tools: <a href='https://x.example'>LinkedIn</a> a_b_c "
                             "[SPC] COMSOL_Multiphysics and &lt;JMP&gt;</p>")
    assert "\\[SPC\\]" in md and "\\<JMP>" in md and "a\\_b\\_c" in md
    result = cvtext.keyword_match(md, "JMP")
    assert result == {"in_cv": ["JMP"], "missing": ["multiphysics", "SPC", "COMSOL"]}


def test_text_is_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(cvtext, "MAX_CHARS", 1000)
    (tmp_path / "cv.txt").write_text("COMSOL " * 1000, encoding="utf-8")
    text, note = cvtext.extract_text(tmp_path / "cv.txt")
    assert note == "" and len(text) == 1000


def make_pdf_bomb(path: Path, pages: int, per_page: int) -> Path:
    """Small file, every page sharing one Flate stream that inflates to per_page bytes."""
    import zlib
    content = b"BT /F1 12 Tf 10 10 Td (Ansys Fluent COMSOL) Tj ET\n"
    comp = zlib.compress(content * (per_page // len(content)), 9)
    kids = " ".join(f"{4 + i} 0 R" for i in range(pages)).encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [" + kids + b"] /Count %d >>" % pages,
            b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(comp) + comp + b"\nendstream"]
    objs += [b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 3 0 R /Resources "
             b"<< /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> >>"] * pages
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    path.write_bytes(bytes(out))
    return path


def test_pdf_content_bomb_is_refused_quickly(tmp_path):
    import time
    path = make_pdf_bomb(tmp_path / "bomb.pdf", pages=20, per_page=3 * 1024 * 1024)
    assert path.stat().st_size < 50_000
    start = time.monotonic()
    text, note = cvtext.extract_text(path)
    assert text is None and "too complex" in note
    assert time.monotonic() - start < 10


def test_pdf_total_content_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(cvtext, "MAX_PDF_TOTAL_CONTENT", 1)
    text, note = cvtext.extract_text(make_pdf(tmp_path / "cv.pdf", CV_LINES))
    assert text is None and "too complex" in note


def test_docx_zip_bomb_is_refused_before_opening(tmp_path, monkeypatch):
    import zipfile
    path = tmp_path / "bomb.docx"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", b"0" * (2 * 1024 * 1024))
    monkeypatch.setattr(cvtext, "MAX_DOCX_UNCOMPRESSED", 1024 * 1024)
    opened = []
    monkeypatch.setitem(sys.modules, "docx", type(sys)("docx"))
    sys.modules["docx"].Document = lambda *a: opened.append(a)
    text, note = cvtext.extract_text(path)
    assert text is None and "unpacks to too much data" in note and opened == []


def test_docx_with_too_many_parts(tmp_path, monkeypatch):
    path = make_docx(tmp_path / "cv.docx", CV_LINES)
    monkeypatch.setattr(cvtext, "MAX_DOCX_ENTRIES", 3)
    text, note = cvtext.extract_text(path)
    assert text is None and "too many parts" in note


def test_extract_text_with_timeout_returns_text(tmp_path):
    path = make_pdf(tmp_path / "cv.pdf", CV_LINES)
    text, note = cvtext.extract_text_with_timeout(path, seconds=60)
    assert note == "" and "Ansys Fluent, COMSOL" in text


def test_extract_text_with_timeout_kills_a_slow_reader(tmp_path):
    path = make_pdf(tmp_path / "cv.pdf", CV_LINES)
    text, note = cvtext.extract_text_with_timeout(path, seconds=0)
    assert text is None and "took longer than 0 s" in note


def test_extract_text_with_timeout_bad_input(tmp_path):
    assert cvtext.extract_text_with_timeout(tmp_path / "missing.pdf", seconds=60)[0] is None
    text, note = cvtext.extract_text_with_timeout(tmp_path / "cv.rtf", seconds=60)
    assert text is None and note.startswith("can't read .rtf")
