"""Final real-document validation: three examination papers checked end to end (import -> validation -> student paper).

The PDFs are not part of the repository. Put them in ``logs/validation/pdfs`` (git-ignored) or point
``EXAM_VALIDATION_PDFS`` at a folder that holds them; a missing document skips its tests.

- Science-SQP.pdf       CBSE Class X sample paper, questions in a bordered number | question | marks grid
- EC18502.pdf           Principles of Digital Signal Processing (Q. code 334596), equation-editor maths
- OM22001-25211048.pdf  Statistical Methods for Engineers (Q. code 323580), data tables

Every expected value below was read off the printed paper. The report is docs/FINAL_REAL_DOCUMENT_VALIDATION.md.

Run:  .venv\\Scripts\\python.exe -m pytest -q tests\\test_real_documents.py
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PDFS = Path(os.environ.get("EXAM_VALIDATION_PDFS", ROOT / "logs" / "validation" / "pdfs"))
os.environ.setdefault("EXAMFORGE_DATA", tempfile.mkdtemp(prefix="examforge-test-"))
sys.path.insert(0, str(ROOT / "backend"))

from app import generator, pipeline  # noqa: E402
from app.richtext import to_plain  # noqa: E402
from app.storage import load_exam  # noqa: E402
from app.validation import exam_stats, validate_exam  # noqa: E402

_cache: dict = {}


def run(name: str):
    path = PDFS / name
    if not path.exists():
        pytest.skip(f"{name} is not in {PDFS} (validation documents are not committed)")
    if name not in _cache:
        job = pipeline.submit(name, path.read_bytes())
        t0 = time.time()
        while job.status in ("queued", "running"):
            time.sleep(0.05)
            assert time.time() - t0 < 120
        assert job.status == "done", job.error
        _cache[name] = load_exam(job.exam_id)
    return _cache[name]


@pytest.fixture(scope="module")
def sci():
    return run("Science-SQP.pdf")


@pytest.fixture(scope="module")
def ec():
    return run("EC18502.pdf")


@pytest.fixture(scope="module")
def om():
    return run("OM22001-25211048.pdf")


def q_(ex, n):
    return next(q for q in ex.questions if q.number == str(n))


def text(q) -> str:
    return to_plain(q.text).strip()


def by_section(ex):
    return [[q for q in ex.questions if q.section_id == s.id] for s in ex.sections]


def issue_codes(q):
    return {i.code for i in q.validation.issues}


def reviewed(ex, decisions: dict):
    """A copy of the exam with the teacher's content-review decisions recorded ({"12": "override", ...})."""
    ex = ex.model_copy(deep=True)
    for q in ex.questions:
        if q.number in decisions:
            q.metadata["content_review"] = {"status": decisions[q.number]}
    validate_exam(ex)
    return ex


# ============================================================ Science-SQP (CBSE Class X, grid layout)
SCI_MARKS = {**{n: 1 for n in range(1, 10)}, 10: 2, 11: 2, 12: 2, 13: 3, 14: 3, 15: 4, 16: 5,
             **{n: 1 for n in range(17, 25)}, 25: 2, 26: 3, 27: 3, 28: 4, 29: 5,
             30: 1, 31: 1, 32: 1, 33: 2, 34: 2, 35: 3, 36: 3, 37: 3, 38: 4, 39: 5}


def test_science_metadata(sci):
    assert sci.title == "SCIENCE – CODE NO. 086"
    assert sci.academic_level == "X (2026-27)"
    assert sci.duration_minutes == 180 and sci.total_marks == 80
    assert "39 questions in 3 sections" in to_plain(sci.instructions)
    assert not sci.metadata.candidate_fields


def test_science_every_question_once_in_order(sci):
    # Q10 used to be lost: its number-only grid row was read as a spanning instruction row
    assert [q.number for q in sci.questions] == [str(n) for n in range(1, 40)]


def test_science_sections_and_marks(sci):
    assert [s.title for s in sci.sections] == ["Section – A", "Section – B", "Section – C"]
    secs = by_section(sci)
    assert [[int(q.number) for q in s] for s in secs] == [list(range(1, 17)), list(range(17, 30)), list(range(30, 40))]
    assert [sum(q.marks for q in s) for s in secs] == [30, 25, 25]
    for q in sci.questions:
        assert q.marks == SCI_MARKS[int(q.number)], q.number
        assert q.metadata["marks_source"] == "marks column", q.number
    assert exam_stats(sci)["computed_total_marks"] == 80


def test_science_grid_is_not_a_data_table(sci):
    # the whole paper sits in a bordered grid; only Q18's real table is a table
    with_tables = [q.number for q in sci.questions if "<table" in q.text or any("<table" in p.text for p in q.parts)]
    assert with_tables == ["18"]
    for q in sci.questions:
        assert not re.match(r"^\d{1,2}\b", text(q)), q.number  # no grid number left in the text


def test_science_internal_choices(sci):
    for n in (11, 16, 26, 29, 34, 39):
        q = q_(sci, n)
        assert q.part_mode == "alternatives" and [p.label for p in q.parts] == ["A", "B"], n
        assert q.marks == SCI_MARKS[n]  # counted once
    for n in (10, 14, 27, 33, 35, 36, 37):
        assert q_(sci, n).part_mode == "all" and len(q_(sci, n).parts) >= 2, n
    # "Attempt either sub-part C or D" inside a case study: kept as printed and flagged, not split into a fake structure
    for n in (15, 28, 38):
        q = q_(sci, n)
        assert "nested_choice" in issue_codes(q) and "<b>OR</b>" in q.text, n


def test_science_assertion_reason_share_their_options(sci):
    for n in (8, 9, 24, 32):
        q = q_(sci, n)
        assert q.type == "assertion_reason" and len(q.options) == 4, n
        assert to_plain(q.options[0].text).startswith("Both A and R are true")
        assert len(to_plain(q.assertion)) > 20 and len(to_plain(q.reason)) > 20, n


def test_science_visually_impaired_versions_are_not_questions(sci):
    assert len(sci.questions) == 39
    vi = [m.title for m in sci.teacher_material if "visually impaired" in m.title]
    assert vi == [f"Question {n}: version for visually impaired students" for n in (2, 16, 21, 22, 26, 28, 35, 37, 38, 39)]
    for q in sci.questions:
        assert "visually impaired" not in text(q).lower(), q.number
    paper = generator.generate(sci)
    assert "visually impaired" not in repr(paper).lower()


def test_science_images(sci):
    assert sci.unassigned_assets == []
    count = {q.number: len(q.assets) + sum(len(p.assets) for p in q.parts) for q in sci.questions}
    assert sum(count.values()) == 14
    assert {n: c for n, c in count.items() if c} == {"2": 1, "14": 1, "16": 2, "21": 4, "22": 1, "28": 2,
                                                     "35": 1, "37": 1, "38": 1}
    q21 = q_(sci, 21)  # picture options: one structure per option, labelled, flagged for a check
    assert [a.caption for a in q21.assets] == ["Option A", "Option B", "Option C", "Option D"]
    assert "picture_options" in issue_codes(q21)


def test_science_student_paper(sci):
    paper = generator.generate(sci)
    assert len(paper["questions"]) == 39 and paper["total_marks"] == 80 and paper["excluded_invalid"] == 0


# ============================================================ EC18502 (DSP, equation editor)
def test_ec_metadata(ec):
    assert ec.title == "B.E./B.TECH. DEGREE EXAMINATIONS, MAY 2026"
    assert ec.subject == "EC18502-PRINCIPLES OF DIGITAL SIGNAL PROCESSING"
    assert ec.academic_level == "Fifth Semester"
    assert ec.duration_minutes == 180 and ec.total_marks == 100
    f = ec.metadata.fields
    assert (f["Question code"], f["Course code"], f["Regulation"]) == ("334596", "EC18502", "2018A")
    assert ec.metadata.candidate_fields == ["Reg. No."]
    assert to_plain(ec.instructions) == ""


def test_ec_parts_and_marks(ec):
    # Part B was missing: "11.(a)" (no space after the number) was not read as a question start
    assert [q.number for q in ec.questions] == [str(n) for n in range(1, 17)]
    secs = by_section(ec)
    assert [len(s) for s in secs] == [10, 5, 1]
    assert [sum(q.marks for q in s) for s in secs] == [20, 70, 10]
    assert [(s.declared_questions, s.declared_total) for s in ec.sections] == [(10, 20), (5, 70), (1, 10)]
    assert exam_stats(ec)["computed_total_marks"] == 100


def test_ec_or_alternatives(ec):
    for n in range(11, 16):
        q = q_(ec, n)
        assert q.part_mode == "alternatives" and [p.label for p in q.parts] == ["a", "b"], n
        assert [p.marks for p in q.parts] == [14, 14], n  # 12(b) and 14(b) are (i) 7 + (ii) 7
        assert q.marks == 14
    assert q_(ec, 12).metadata["part_marks_breakdown"] == {"b": "7 + 7"}
    assert "(ii) Realize" in to_plain(q_(ec, 12).parts[1].text)
    assert "(7)" not in to_plain(q_(ec, 12).parts[1].text)


def test_ec_course_outcomes(ec):
    cos = [q.metadata.get("course_outcome") for q in ec.questions]
    assert cos == ["CO1", "CO1", "CO2", "CO2", "CO3", "CO3", "CO4", "CO4", "CO5", "CO5", "CO1", "CO2", "CO3", "CO4", "CO5", "CO1"]
    for q in ec.questions:
        assert not re.search(r"\bCO\d\b|\bRBT\b", text(q)), q.number


def test_ec_maths(ec):
    assert q_(ec, 2).text.replace(" ", "").startswith("Compute<i>W</i><sub>16</sub><sup>4</sup>")
    assert "DIT-FFT" in to_plain(q_(ec, 11).parts[0].text)
    # MathType fallback glyphs in 12(a): never presented as correct, the teacher is told to fix it
    assert "equation_unreadable" in issue_codes(q_(ec, 12))
    for n in (13, 14):
        assert issue_codes(q_(ec, n)) & {"equation_unreadable", "equation_check"}, n


# ============================================================ OM22001 (statistics, data tables)
def test_om_metadata(om):
    assert om.title == "B.E. / B.TECH. DEGREE EXAMINATIONS, MAY 2026"
    assert om.subject == "OM22001 –STATISTICAL METHODS FOR ENGINEERS"
    assert om.academic_level == "Sixth Semester"
    assert om.duration_minutes == 180 and om.total_marks == 100
    f = om.metadata.fields
    assert (f["Question code"], f["Course code"], f["Regulation"]) == ("323580", "OM22001", "2022")
    # "Engineering." (the wrapped end of CO4) used to become the student instructions
    assert to_plain(om.instructions) == ""
    co4 = next(h for h in om.metadata.header_lines if h.startswith("CO4"))
    assert co4.endswith("in the field of Engineering.")


def test_om_parts_and_marks(om):
    assert [q.number for q in om.questions] == [str(n) for n in range(1, 27)]
    secs = by_section(om)
    assert [len(s) for s in secs] == [20, 5, 1]
    assert [sum(q.marks for q in s) for s in secs] == [40, 50, 10]
    for n in range(21, 26):
        q = q_(om, n)
        assert q.part_mode == "alternatives" and [p.marks for p in q.parts] == [10, 10] and q.marks == 10
        assert q.metadata.get("course_outcome") == f"CO{n - 20}"
    assert exam_stats(om)["computed_total_marks"] == 100
    # Q18's equation must be confirmed by the teacher first (review gate); then the full paper generates
    ex = reviewed(om, {"18": "corrected"})
    paper = generator.generate(ex)
    assert len(paper["questions"]) == 26 and paper["total_marks"] == 100


def test_om_tables(om):
    q24a = q_(om, 24).parts[0].text
    # the table runs across the page break: its first row ("Mathematics") was a separate fragment
    assert q24a.count("<table") == 1
    assert "<td>Mathematics</td><td>72</td>" in q24a
    q23a = q_(om, 23).parts[0].text
    assert "<td>First group</td><td>18</td><td>20</td>" in q23a
    q21b = q_(om, 21).parts[1].text
    assert "<td>60-70</td>" in q21b  # a wrapped cell used to read "60- 70"
    q23b = q_(om, 23).parts[1].text
    assert "<td>1000</td>" in q23b and "<td>600</td>" in q23b  # "100 0" / "60 0"


def test_om_line_broken_label_is_not_an_option(om):
    # "... compute the mean square for factor" / "A." : the A. ends the sentence, it is not option A
    q = q_(om, 15)
    assert q.options == [] and text(q).endswith("mean square for factor A.")
    assert q.validation.status != "error"


def test_no_header_label_becomes_a_question(sci, ec, om):
    for ex in (sci, ec, om):
        for q in ex.questions:
            t = text(q).lower()
            assert not t.startswith(("reg. no", "course outcome", "time:", "max. marks", "part-", "section")), (ex.title, q.number)
