"""Regression tests for paper header, marks and question text (fixtures/user_samples/ME18701.pdf).

Expected values were read off the printed PDF. The application knows none of them: every test runs the
complete import pipeline (PDF importer -> segmenter -> validation) and, where it matters, generates the
student paper.

Before the fix:
- the title was "Reg. No." (the label printed above the register-number boxes) and the subject was
  "STATEMENT RBT" (column headers of the course-outcome table);
- the "CO RBT" / "LEVEL" column headers were read as section headings, so Part A and Part C lost their
  marks (each question 1 mark) and the paper added up to 81 instead of 100;
- Q1-Q10 kept their "1 2" CO / RBT columns, and Q16 read
  "16. Discuss ... for the (10) 1 3 given example shown in figure 16. s".

Run:  .venv\\Scripts\\python.exe -m pytest -q tests\\test_me18701_extraction.py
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
SAMPLES = ROOT / "fixtures" / "user_samples"
os.environ.setdefault("EXAMFORGE_DATA", tempfile.mkdtemp(prefix="examforge-test-"))
sys.path.insert(0, str(ROOT / "backend"))

from app import generator, pipeline  # noqa: E402
from app.richtext import to_plain  # noqa: E402
from app.storage import load_exam  # noqa: E402
from app.validation import exam_stats, validate_exam  # noqa: E402

PART_A = ["Differentiate between discrete and continuous models.",
          "Indicate the wrong statement:",
          "When will beam element replace the bar element in modeling the structures? Why?",
          "What are linear and quadratic elements?",
          "How many degrees of freedom are there per node in a plane stress problem?",
          "List the various applications of an Axisymmetric element in engineering analysis.",
          "Write the general form of the equation of motion for undamped vibration.",
          "What is the difference between lumped and distributed mass?",
          "Differentiate Iso-parametric, Sub-parametric and Super-parametric elements.",
          "Name a few commercially available FEA packages."]
# (CO, RBT level) printed in the columns next to Q1-Q10
PART_A_COLUMNS = [("1", "2"), ("1", "2"), ("2", "2"), ("2", "2"), ("3", "2"), ("3", "2"), ("4", "2"), ("4", "2"), ("5", "2"), ("5", "2")]
Q16 = "Discuss and illustrate the general steps of finite element analysis for the given example shown in figure 16."

# figure -> (question, part)
FIGURES = {"12a": ("12", "a"), "12b": ("12", "b"), "13a": ("13", "a"), "13b": ("13", "b"), "15a": ("15", "a"), "16": ("16", None)}


@pytest.fixture(scope="module")
def me():
    job = pipeline.submit("ME18701.pdf", (SAMPLES / "ME18701.pdf").read_bytes())
    t0 = time.time()
    while job.status in ("queued", "running"):
        time.sleep(0.05)
        assert time.time() - t0 < 120
    assert job.status == "done", job.error
    return load_exam(job.exam_id)


def q_(ex, n):
    return next(q for q in ex.questions if q.number == str(n))


def section_of(ex, q):
    return next(s for s in ex.sections if s.id == q.section_id)


# ---------------------------------------------------------------- 1. metadata
def test_examination_metadata(me):
    assert me.title == "B.E. / B.TECH. DEGREE EXAMINATIONS, MAY 2026"
    assert me.title.lower() == "b.e. / b.tech. degree examinations, may 2026"
    assert me.academic_level == "Seventh Semester"
    assert me.subject == "ME18701 – FINITE ELEMENT ANALYSIS"
    assert me.metadata.fields["Department"] == "Mechanical Engineering"
    assert me.duration_minutes == 180
    assert me.total_marks == 100
    assert me.metadata.fields["Question code"] == "828841"
    assert me.metadata.fields["Course code"] == "ME18701"
    assert me.metadata.fields["Regulation"] == "2018/2018A"


def test_header_labels_are_not_values(me):
    # "Reg. No." is a blank for the candidate, never the title; column headers never become the subject
    assert me.metadata.candidate_fields == ["Reg. No."]
    labels = {"reg. no.", "statement rbt", "outcomes level", "co rbt", "level", "marks co rbt"}
    for value in [me.title, me.subject, me.academic_level, me.institution, *me.metadata.fields.values()]:
        assert value.strip().lower() not in labels, value
    assert not any(s.title.strip().upper() in ("LEVEL", "CO RBT") for s in me.sections)
    cmap = {c["text"]: c["class"] for c in me.import_report.content_map}
    assert cmap["Reg. No."] == "candidate_field"
    for header in ("CO RBT", "LEVEL", "Marks CO RBT", "COURSE STATEMENT RBT", "OUTCOMES LEVEL"):
        assert cmap[header] == "column_header", header


def test_course_outcome_table_stays_out_of_the_instructions(me):
    # wrapped lines of the CO table ("mechanical systems.", "structural members.") used to become student instructions
    assert "mechanical systems" not in to_plain(me.instructions).lower()
    assert "structural members" not in to_plain(me.instructions).lower()
    outcomes = [h for h in me.metadata.header_lines if h.startswith("CO")]
    assert [h.split(":")[0] for h in outcomes] == ["CO1", "CO2", "CO3", "CO4", "CO5"]
    assert outcomes[0] == "CO1: The students will apply the principles involved in the finite element approach on mechanical systems."
    assert outcomes[2].endswith("analyze the stresses in structural members.")
    assert outcomes[4].endswith("stiffness matrix for Isoparametric elements")


def test_student_paper_header(me):
    paper = generator.generate(me)
    assert paper["title"] == me.title and paper["subject"] == me.subject
    assert paper["academic_level"] == "Seventh Semester"
    assert paper["duration_minutes"] == 180
    assert "Reg. No." not in repr({k: paper[k] for k in ("title", "subject", "academic_level", "institution")})
    assert "mechanical systems" not in to_plain(paper["instructions"]).lower()


# ---------------------------------------------------------------- 2. marks
def test_three_sections_and_their_marks(me):
    secs = me.sections
    assert [s.title.split("(")[0].strip() for s in secs] == ["PART- A", "PART- B", "PART- C"]
    assert [(s.declared_questions, s.marks_per_question, s.declared_total) for s in secs] == [(10, 2, 20), (5, 14, 70), (1, 10, 10)]
    by_sec = {s.id: [q for q in me.questions if q.section_id == s.id] for s in secs}
    assert [[q.number for q in by_sec[s.id]] for s in secs] == [[str(n) for n in range(1, 11)], [str(n) for n in range(11, 16)], ["16"]]
    assert [sum(q.marks for q in by_sec[s.id]) for s in secs] == [20, 70, 10]
    stats = exam_stats(me)
    assert [(x["computed_marks"], x["declared_marks"]) for x in stats["section_marks"]] == [(20, 20), (70, 70), (10, 10)]


def test_question_marks(me):
    for n in range(1, 11):
        assert q_(me, n).marks == 2, n
    for n in range(11, 16):
        assert q_(me, n).marks == 14, n
    assert q_(me, 16).marks == 10
    assert q_(me, 16).metadata["marks_source"] == "marks column"


def test_total_is_100_everywhere(me):
    assert sum(q.marks for q in me.questions) == 100
    assert exam_stats(me)["computed_total_marks"] == 100
    paper = generator.generate(me)
    assert len(paper["questions"]) == 16 and paper["excluded_invalid"] == 0
    assert paper["total_marks"] == 100
    assert not any("marks" in w and "declares" in w for w in me.import_report.warnings), me.import_report.warnings


def test_or_alternatives_count_once(me):
    for n in range(11, 16):
        q = q_(me, n)
        assert q.part_mode == "alternatives"
        assert [p.label for p in q.parts] == ["a", "b"]
        assert [p.marks for p in q.parts] == [14, 14]
        assert q.marks == 14  # not 28: the student answers either (a) or (b)
    paper = generator.generate(me)
    for pq in paper["questions"]:
        if pq["parts"]:
            assert pq["part_mode"] == "alternatives" and pq["marks"] == 14
            assert sum(p["marks"] for p in pq["parts"]) == 28  # each alternative keeps its own printed marks


def test_teacher_edits_to_part_marks_never_double_count(me):
    ex = me.model_copy(deep=True)
    q = q_(ex, 12)
    q.parts[1].marks = 12  # uneven alternatives: the question is worth the larger one
    validate_exam(ex)
    assert q.marks == 14
    q.part_mode = "all"  # if the teacher makes them sub-parts, both are answered and both count
    validate_exam(ex)
    assert q.marks == 26
    q.parts[0].marks = None  # incomplete part marks: the question keeps its own marks
    validate_exam(ex)
    assert q.marks == 26


# ---------------------------------------------------------------- 3. question text
def test_part_a_text_without_table_columns(me):
    for n, (want, (co, rbt)) in enumerate(zip(PART_A, PART_A_COLUMNS), start=1):
        q = q_(me, n)
        assert to_plain(q.text).strip() == want, n
        assert q.metadata["course_outcome"] == f"CO{co}" and q.metadata["rbt_level"] == rbt, n
    assert [to_plain(o.text).strip()[:30] for o in q_(me, 2).options] == [
        "FEA is a method to get the num", "Many times, partial differenti",
        "FEA is not useful for solving ", "Analytical solutions for coupl"]


def test_q16_text_is_clean(me):
    q = q_(me, 16)
    text = to_plain(q.text).strip()
    assert text == Q16
    assert not text.startswith("16")
    assert "(10)" not in text and not re.search(r"\b1 3\b", text)
    assert not re.search(r"\s[a-z]$", text)  # no stray OCR character
    assert q.parts == []
    assert [a.figure for a in q.assets] == ["16"]  # the diagram is still there


def test_part_texts_have_no_marks_columns(me):
    for n in range(11, 16):
        for p in q_(me, n).parts:
            t = to_plain(p.text).strip()
            assert not re.search(r"\(\s*14\s*\)", t), (n, p.label, t)
            assert not re.match(r"^\(?[ab]\)", t), (n, p.label, t)
            assert t and not re.search(r"\s\d\s+\d\s*$", t), (n, p.label, t)  # no trailing CO / RBT columns


# ---------------------------------------------------------------- 4. earlier fixes still hold
def test_image_associations_unchanged(me):
    for fig, (num, label) in FIGURES.items():
        q = q_(me, num)
        imgs = q.assets if label is None else next(p for p in q.parts if p.label == label).assets
        assert len(imgs) == 1, (fig, imgs)
        a = imgs[0]
        # Figures 12(a)/(b) print their caption inside the picture: they are matched by the part's reference
        # to that figure and layout; the others by caption <-> reference
        assert a.figure == fig or f"figure {fig}" in a.association.evidence.lower(), (fig, a.figure, a.association.evidence)
        assert a.association.confidence == "high" and a.page_url
        assert a.association.method == ("reference_layout" if fig.startswith("12") else "caption_reference"), fig
    q14 = q_(me, 14)
    assert not q14.assets and not any(p.assets for p in q14.parts)
    assert me.unassigned_assets == []
