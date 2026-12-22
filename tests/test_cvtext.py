"""apptracker/cvtext.py: CV text extraction for the search index
(TRACKER_SPEC.md 5.2, 12). Only generated sample CVs; no real files."""
import math
import multiprocessing
import sys
import time
from pathlib import Path

import pytest

from apptracker import cvtext

CV_LINES = [
    "Jane Q. Sample - Thermal engineer",
    "Skills: Ansys Fluent, COMSOL, MATLAB, heat transfer, CFD, warpage simulation",
    "Lab: SEM imaging, wafer-level packaging, solder reflow",
]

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
    assert note.startswith("can't read ") and note.endswith(("files", "extension"))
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
    assert text is None and note and "keyword" not in note
    assert note.startswith(("could not read the", "the .docx is damaged")), note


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
    assert text is None and note in ("the PDF is password-protected", "the PDF is encrypted")


def test_missing_file_and_bad_argument(tmp_path):
    assert cvtext.extract_text(tmp_path / "nope.pdf")[0] is None
    assert cvtext.extract_text(tmp_path / "nope.pdf")[1] == "file not found"
    text, note = cvtext.extract_text(None)
    assert text is None and note == "could not read the CV (TypeError)"


# ---------------------------------------------------------------- bounds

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
    assert time.monotonic() - start < 30          # generous: catches a hang, not slow CI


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


# ---------------------------------------------------------------- round 3 (T2)

def _hanging_reader(path):
    """Runs in the child process (importable as tests.test_cvtext._hanging_reader):
    a reader that never finishes, like pypdf spinning on a hostile PDF."""
    Path(path + ".started").write_text("x", encoding="utf-8")
    time.sleep(300)
    return "never", ""


def _junk_reader(path):
    return 42


def test_extract_text_with_timeout_kills_a_hanging_reader(tmp_path):
    path = tmp_path / "cv.txt"
    path.write_text("Ansys Fluent", encoding="utf-8")
    start = time.monotonic()
    text, note = cvtext.extract_text_with_timeout(path, seconds=3, reader=_hanging_reader)
    elapsed = time.monotonic() - start
    assert (text, note) == (None, "reading the CV took longer than 3 s")
    assert (tmp_path / "cv.txt.started").exists()       # the reader really ran, then hung
    assert 3 <= elapsed < 3 + 10                         # timeout + process start/stop margin
    assert not [p for p in multiprocessing.active_children() if p.name == "cvtext-extract"]


def test_extract_text_with_timeout_rejects_junk_results(tmp_path):
    text, note = cvtext.extract_text_with_timeout(tmp_path / "cv.txt", seconds=60,
                                                  reader=_junk_reader)
    assert (text, note) == (None, "the CV reader returned nothing usable")
    assert not [p for p in multiprocessing.active_children() if p.name == "cvtext-extract"]


@pytest.mark.parametrize("value,expected", [
    (5, 5.0), ("2.5", 2.5), (-3, 0.0), (math.inf, cvtext.MAX_TIMEOUT), (1e9, cvtext.MAX_TIMEOUT),
    (math.nan, cvtext.DEFAULT_TIMEOUT), ("soon", cvtext.DEFAULT_TIMEOUT),
    (None, cvtext.DEFAULT_TIMEOUT), (10**400, cvtext.DEFAULT_TIMEOUT),
])
def test_timeout_values_are_sanitized(value, expected):
    assert cvtext._timeout(value) == expected


def test_no_keyword_match_left():
    """Dropped 2026-12-22 (the user reads the JD and applies by hand)."""
    for name in ("keyword_match", "KNOWN_TOOLS", "SKIPPED", "MAX_TOOL_TERMS"):
        assert not hasattr(cvtext, name), name
    assert "scraper.classify" not in Path(cvtext.__file__).read_text(encoding="utf-8")
    assert set(cvtext.__all__) <= set(dir(cvtext))
