"""Layout regressions found while validating real papers (docs/FINAL_REAL_DOCUMENT_VALIDATION.md).

These build small PDFs with PyMuPDF so they run without the original documents:
- questions set in a bordered "number | question | marks" grid (CBSE sample papers) were cut up as data tables;
- "11.(a)" (no space after the number) was not a question start, so a whole Part B was lost;
- a sentence wrapped before its last word "A." became a one-option MCQ;
- wrapped table cells read "60- 70" / "20 0".

Run:  .venv\\Scripts\\python.exe -m pytest -q tests\\test_pdf_layout_regressions.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("EXAMFORGE_DATA", tempfile.mkdtemp(prefix="examforge-test-"))
sys.path.insert(0, str(ROOT / "backend"))

import pymupdf as fitz  # noqa: E402

from app import generator, pipeline  # noqa: E402
from app.importers.pdf_importer import DECORATION, _join_cell_lines  # noqa: E402
from app.richtext import to_plain  # noqa: E402
from app.storage import load_exam  # noqa: E402
from app.validation import exam_stats  # noqa: E402


def run(name: str, data: bytes):
    job = pipeline.submit(name, data)
    t0 = time.time()
    while job.status in ("queued", "running"):
        time.sleep(0.05)
        assert time.time() - t0 < 60
    assert job.status == "done", job.error
    return load_exam(job.exam_id)


def text_pdf(lines: list[str]) -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    y = 60
    for s in lines:
        page.insert_text((50, y), s, fontsize=11)
        y += 22
    return doc.tobytes()


def q_(ex, n):
    return next(q for q in ex.questions if q.number == str(n))


# ---------------------------------------------------------------- bordered question grid
GRID = [("1", "Which gas is released by green plants during photosynthesis in sunlight?", "1"),
        ("2", "Explain why the sky appears blue to an observer on a clear day.", "2"),
        ("3", "Describe the path of light through a glass prism with a labelled diagram.", "3")]


def grid_pdf() -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((230, 60), "SCIENCE SAMPLE PAPER", fontsize=13)
    page.insert_text((250, 85), "Section – A", fontsize=12)
    xs, top, h = [50, 80, 520, 545], 100, 46
    bottom = top + h * len(GRID)
    for i in range(len(GRID) + 1):
        page.draw_line((xs[0], top + i * h), (xs[-1], top + i * h), width=0.8)
    for x in xs:
        page.draw_line((x, top), (x, bottom), width=0.8)
    for i, (n, q, m) in enumerate(GRID):
        y = top + i * h + 18
        page.insert_text((58, y), n, fontsize=11)
        page.insert_text((86, y), q, fontsize=10)
        page.insert_text((529, y), m, fontsize=11)
    return doc.tobytes()


@pytest.fixture(scope="module")
def grid():
    return run("grid.pdf", grid_pdf())


def test_question_grid_is_read_as_questions(grid):
    assert [q.number for q in grid.questions] == ["1", "2", "3"]
    for (n, want, m), q in zip(GRID, grid.questions):
        assert to_plain(q.text).strip() == want
        assert q.marks == float(m) and q.metadata["marks_source"] == "marks column"
        assert "<table" not in q.text
    assert exam_stats(grid)["computed_total_marks"] == 6
    assert any("bordered grid" in w for w in grid.import_report.warnings)


# ---------------------------------------------------------------- "11.(a)"
def test_number_directly_followed_by_part_label():
    ex = run("parts.pdf", text_pdf([
        "PART- B (2 x 14 = 28 Marks)",
        "11.(a) Compute the DFT of a sequence x[n] using the DIT-FFT algorithm. (14)",
        "OR",
        "(b) Derive the overlap add method for filtering long sequences. (14)",
        "12.(a) Explain the bilinear transformation with an example. (14)",
        "OR",
        "(b) Explain the impulse invariant method of filter design. (14)",
    ]))
    assert [q.number for q in ex.questions] == ["11", "12"]
    for q in ex.questions:
        assert q.part_mode == "alternatives" and [p.label for p in q.parts] == ["a", "b"]
        assert [p.marks for p in q.parts] == [14, 14] and q.marks == 14
    assert exam_stats(ex)["computed_total_marks"] == 28
    assert generator.generate(ex)["total_marks"] == 28


# ---------------------------------------------------------------- a wrapped "A." is not an option
def test_wrapped_sentence_end_is_not_an_option():
    ex = run("wrap.pdf", text_pdf([
        "1. Given a two-way classification with 3 levels of factor A and 4 levels of factor B, find the mean square for factor",
        "A.",
        "2. What is a Latin square design?",
    ]))
    q = q_(ex, 1)
    assert q.options == []
    assert to_plain(q.text).strip().endswith("mean square for factor A.")
    assert [q.number for q in ex.questions] == ["1", "2"]


def test_labels_printed_alone_still_open_options():
    # picture options: the labels stand alone under a question that ends with "?"
    ex = run("lone.pdf", text_pdf(["1. Which of the following pairs of compounds are isomers?", "A.", "B.", "C.", "D.",
                                   "2. What is a homologous series?"]))
    assert [o.label for o in q_(ex, 1).options] == ["A", "B", "C", "D"]


# ---------------------------------------------------------------- table cells
@pytest.mark.parametrize("cell, want", [("20\n0", "200"), ("60-\n70", "60-70"), ("Mathematic\ns", "Mathematics"),
                                        ("Number of\ncompanies", "Number of companies"), ("2–6", "2–6")])
def test_wrapped_table_cells_are_joined(cell, want):
    assert _join_cell_lines(cell) == want


def test_dashed_rule_is_decoration():
    assert DECORATION.match("- - - - - - -")
    assert not DECORATION.match("- x - y")
