"""T2 round 3 fixes in tracker files: the search index stores the JD as plain
text (no Markdown escapes), and path lengths are counted the way Windows
counts them (UTF-16 units). tmp_path only; generated sample files."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from apptracker import index as ix
from apptracker import storage
from apptracker.index import Index
from apptracker.storage import DataFolderError, Store
from scraper import jd

WIDE = "\U0002070e"            # CJK Extension B: one character, two UTF-16 units


def clock():
    return datetime(2026, 12, 22, 12, 0, 0)


def pdf_bytes() -> bytes:
    return b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\n% x\ntrailer<</Root 1 0 R>>\n%%EOF\n"


# ---------------------------------------------------------------- index

@pytest.mark.parametrize("mode", ["fts5", "like"])
def test_index_stores_the_jd_without_markdown_escapes(tmp_path, mode):
    if mode == "fts5" and not ix.fts5_available():
        pytest.skip("SQLite build has no FTS5")
    s = Store(tmp_path / "data", clock=clock)
    rec = s.create_from_job({"id": "Micron:JR9", "company": "Micron", "title": "Etch Engineer"})
    md = jd.html_to_markdown("<p>Use C++ and &lt;JMP&gt; [SPC] a_b | ~x~ on wafer_lots</p>")
    assert "\\<JMP>" in md and "wafer\\_lots" in md
    s.save_jd(rec["id"], md)
    idx = Index(tmp_path / "home" / "index.sqlite3", use_fts=(mode == "fts5"))
    idx.sync(s)
    res = idx.search("wafer_lots")
    assert [r["id"] for r in res] == [rec["id"]]
    snippet = "".join(p["text"] for sn in res[0]["snippets"] if sn["field"] == "jd"
                      for p in sn["parts"])
    assert "C++ and <JMP> [SPC] a_b | ~x~ on wafer_lots" in snippet
    assert "\\" not in snippet
    assert [r["id"] for r in idx.search("JMP SPC")] == [rec["id"]]
    idx.close()


def test_jd_text_keeps_plain_text_as_it_is():
    assert ix._jd_text("plain text, no escapes") == "plain text, no escapes"
    assert ix._jd_text(r"a \* b \\ c") == "a * b \\ c"


# ---------------------------------------------------------------- UTF-16 path lengths

def test_wlen_and_wcut():
    assert storage.wlen("abc") == 3 and storage.wlen(WIDE * 3) == 6
    assert storage.wlen("ệ文") == 2
    assert storage._wcut(WIDE * 5, 5) == WIDE * 2          # never half a character
    assert storage._wcut("ab" + WIDE, 3) == "ab"
    assert storage._wcut("abc", 10) == "abc" and storage._wcut("abc", 0) == ""


def test_wide_file_name_at_the_longest_root_is_shortened(tmp_path):
    base = str(tmp_path / "r")
    if len(base) > storage.MAX_DATA_FOLDER_LEN - 5:
        pytest.skip("temp dir path too long for this check")
    root = Path(base + "z" * (storage.MAX_DATA_FOLDER_LEN - len(base)))
    assert storage.wlen(str(root)) == storage.MAX_DATA_FOLDER_LEN == 131
    s = Store(root, clock=clock)
    assert s.file_name_max == storage.MIN_FILE_NAME
    rec = s.create_from_job({"id": "A:1", "company": WIDE * 20, "title": WIDE * 60})
    name = WIDE * 60 + ".pdf"
    for _ in range(3):                                   # collisions: "(2)", "(3)"
        e = s.add_file(rec["id"], pdf_bytes(), name)
        assert e["file"].endswith(".pdf") and WIDE in e["file"]
        assert storage.wlen(e["file"]) <= storage.MIN_FILE_NAME
        assert e["original_name"] == name
    s.remove_file(rec["id"], e["file"])                 # into trash/<folder> - files/
    for i in range(3):                                   # folder-name collisions
        s.create_from_job({"id": f"A:{i + 2}", "company": WIDE * 20, "title": WIDE * 60})
    s.delete(rec["id"])
    every = list(root.rglob("*"))
    assert every and max(storage.wlen(str(p)) for p in every) <= storage.WIN_MAX_PATH
    assert all(storage.wlen(p.name) <= storage.FOLDER_NAME_MAX
               for p in s.applications_dir.iterdir())


def test_wide_characters_in_the_data_folder_count_double(tmp_path):
    base = str(tmp_path / "r")
    room = storage.MAX_DATA_FOLDER_LEN - len(base)
    if room < 10:
        pytest.skip("temp dir path too long for this check")
    root = base + WIDE * (room // 2 + 1)                 # <= 131 characters, > 131 units
    assert len(root) <= storage.MAX_DATA_FOLDER_LEN < storage.wlen(root)
    with pytest.raises(DataFolderError, match="260 characters"):
        Store(root, clock=clock)
    assert not Path(root).exists()
    ok = base + WIDE * (room // 2)                       # fits: accepted and usable
    s = Store(ok, clock=clock)
    rec = s.create_from_job({"id": "B:1", "company": "Co", "title": "T"})
    e = s.add_file(rec["id"], pdf_bytes(), WIDE * 60 + ".pdf")
    path = s.folder_of(rec["id"]) / e["file"]
    assert path.is_file() and storage.wlen(str(path)) <= storage.WIN_MAX_PATH
