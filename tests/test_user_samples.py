"""Regression tests on the four user-supplied sample papers (fixtures/user_samples).

The same physics paper in four forms: plain Markdown with a teacher key table,
PDF, DOCX, and Markdown with inline "Correct answer:" / "Expected answer:" lines
plus a consolidated key. The expectations below are what a teacher reading the
paper would write down; they are not encoded in the importers.

Run:  .venv\\Scripts\\python.exe -m pytest -q tests
"""
from __future__ import annotations

import json
import os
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

FILES = ["Sample_Physics_Exam.md", "Sample_Physics_Exam.pdf", "Sample_Physics_Exam.docx", "Sample_Physics_Exam_With_Answers.md"]
TYPES = {1: "mcq_single", 2: "mcq_single", 3: "mcq_single", 4: "mcq_single", 5: "mcq_single", 6: "mcq_multi", 7: "true_false",
         8: "fill_blank", 9: "match_following", 10: "assertion_reason", 11: "numerical", 12: "numerical", 13: "long_answer", 14: "numerical"}
MARKS = {1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 2, 7: 1, 8: 1, 9: 2, 10: 1, 11: 2, 12: 2, 13: 3, 14: 2}
LABELS = {1: ["B"], 2: ["B"], 3: ["C"], 4: ["B"], 5: ["A"], 6: ["A", "C"], 10: ["B"]}

_cache: dict = {}


def exam(name: str):
    if name not in _cache:
        job = pipeline.submit(name, (SAMPLES / name).read_bytes())
        t0 = time.time()
        while job.status in ("queued", "running"):
            time.sleep(0.05)
            assert time.time() - t0 < 120
        assert job.status == "done", job.error
        _cache[name] = load_exam(job.exam_id)
    return _cache[name]


@pytest.mark.parametrize("name", FILES)
def test_metadata_instructions_sections(name):
    ex = exam(name)
    assert ex.title == "Grade 12 Physics — Electricity & Magnetism"
    assert ex.subject == "Physics" and ex.academic_level == "Grade 12"
    assert ex.duration_minutes == 45 and ex.total_marks == 21
    # instructions are stored as instructions, none of them became a question
    lines = [l for l in ex.instructions.split("\n") if l.strip()]
    assert lines[0] == "1. Answer all questions." and len(lines) in (5, 6)
    assert [s.title.split(" — ")[0] for s in ex.sections] == ["Section A", "Section B", "Section C", "Section D"]
    assert all("Candidate" not in to_plain(q.text) for q in ex.questions)


@pytest.mark.parametrize("name", FILES)
def test_questions_types_marks_answers(name):
    ex = exam(name)
    assert [q.number for q in ex.questions] == [str(n) for n in range(1, 15)]
    assert sum(q.marks for q in ex.questions) == 21
    for q in ex.questions:
        n = int(q.number)
        assert q.type == TYPES[n], (n, q.type)
        assert q.marks == MARKS[n], (n, q.marks)
        assert q.answer.status == "extracted", (n, q.answer)
        assert "mark" not in to_plain(q.text).lower(), (n, q.text)  # "[2 marks | ...]" tag removed
        assert "____" not in to_plain(q.text) or n == 8  # answer space is not question text
        if n in LABELS:
            assert [o.label for o in q.options if o.id in q.answer.option_ids] == LABELS[n], n
        assert q.validation.status == "ok", (n, [i.code for i in q.validation.issues])
    q = {int(q.number): q for q in ex.questions}
    assert len(q[1].options) == 4 and to_plain(q[1].options[1].text) == "Farad (F)"
    assert q[7].answer.option_ids == ["true"]
    assert q[8].answer.text == ["Coulomb"]
    assert q[9].answer.pairs == {"0": 2, "1": 1, "2": 0, "3": 3}
    assert [to_plain(x) for x in q[9].match.right] == ["Coulomb (C)", "Ohm (Ω)", "Volt (V)", "Weber (Wb)"]
    assert "mechanical force" in to_plain(q[10].assertion) and to_plain(q[10].reason).endswith("magnetic field.")
    assert "current-carrying" in to_plain(q[4].text)
    assert "flux" in " ".join(q[13].answer.text) or "Faraday" in " ".join(q[13].answer.text)
    assert "ε = −N × ΔΦ/Δt" in " ".join(q[13].answer.text)  # the minus (another font in the PDF) stays in place


def test_inline_answers_cross_checked_with_consolidated_key():
    ex = exam("Sample_Physics_Exam_With_Answers.md")
    q = {int(q.number): q for q in ex.questions}
    assert q[11].answer.text == ["3 A"] and "I = V/R" in q[11].explanation  # Correct answer + Expected answer kept apart
    assert all("inline answer line" in q[n].answer.note for n in q)
    assert all("agrees with the consolidated key" in q[n].answer.note for n in q if n != 13)


@pytest.mark.parametrize("name", FILES)
def test_teacher_material_kept_out_of_student_paper(name):
    ex = exam(name)
    assert ex.teacher_material and any(m.kind == "answer_key" for m in ex.teacher_material)
    paper = generator.generate(ex)
    raw = json.dumps(paper, ensure_ascii=False)
    for field in ('"answer":', '"option_ids":', '"explanation":', '"teacher_material":', '"candidate_fields":', '"pairs":'):
        assert field not in raw
    for needle in ("Marking note", "Accept equivalent wording", "12/4", "10/2", "This section is included to test",
                   "consolidated answer key is provided"):
        assert needle not in raw


def test_numerical_grading_and_submission():
    ex = exam("Sample_Physics_Exam.md")
    paper = generator.generate(ex)
    qs = {q["number"]: q for q in paper["questions"]}
    resp = {qs["11"]["id"]: {"working": "I = 12/4", "answer": "3 A"}, qs["12"]["id"]: {"answer": "4 ohm"},
            qs["14"]["id"]: {"answer": "5μF"}, qs["7"]["id"]: "true", qs["8"]["id"]: "coulomb"}
    res = generator.grade(paper["paper_id"], resp)
    d = {x["id"]: x for x in res["details"]}
    assert d[qs["11"]["id"]]["status"] == "correct" and d[qs["11"]["id"]]["awarded"] == 2
    assert d[qs["12"]["id"]]["status"] == "pending_manual"  # wrong value: teacher checks the working
    assert d[qs["14"]["id"]]["status"] == "correct"
    assert d[qs["7"]["id"]]["status"] == "correct" and d[qs["8"]["id"]]["status"] == "correct"


def test_numbered_paragraphs_are_not_all_questions():
    """Generic rules, no fixture knowledge: numbered instructions / answer-key lines are not questions."""
    from app.importers.blocks import Block
    from app.importers.segmenter import segment
    B = lambda kind, text, **k: Block(kind=kind, text=text, plain=text, **k)  # noqa: E731
    blocks = [B("heading", "Weekly Quiz"), B("para", "Time: 20 minutes    Max. Marks: 3"), B("heading", "Instructions"),
              B("para", "1. Attempt all questions."), B("para", "2. Each question carries one mark."),
              B("para", "1. Which gas do plants absorb?"), B("para", "(a) Oxygen"), B("para", "(b) Carbon dioxide"),
              B("para", "2. Water boils at ____ °C at sea level."),
              B("para", "3. Explain photosynthesis. [1 mark]"),
              B("heading", "Answer key"), B("para", "1. b"), B("para", "2. 100")]
    res = segment(blocks, "quiz.md", "markdown")
    assert [q.number for q in res.questions] == ["1", "2", "3"]
    assert res.instructions.count("\n") == 1 and res.duration_minutes == 20 and res.total_marks == 3
    assert res.questions[0].answer.status == "extracted" and res.questions[1].answer.text == ["100"]
    assert res.questions[2].answer.status == "missing"  # never invented
    assert any("none was invented" in w and "3" in w for w in res.warnings)


def test_two_papers_in_one_pdf_keep_instructions_out_of_questions():
    import pymupdf as fitz
    src = fitz.open(SAMPLES / "Sample_Physics_Exam.pdf")
    out = fitz.open()
    out.insert_pdf(src)
    out.insert_pdf(src)
    job = pipeline.submit("two_copies.pdf", out.tobytes())
    while job.status in ("queued", "running"):
        time.sleep(0.05)
    assert job.status == "done", job.error
    ex = load_exam(job.exam_id)
    assert len(ex.questions) == 28
    assert not any(to_plain(q.text).startswith(("Answer all questions", "Questions 1–5")) for q in ex.questions)
    # numbers repeat, so the key cannot be matched with certainty: flagged, never guessed
    assert all(q.answer.status == "uncertain" for q in ex.questions)


def test_job_status_survives_a_restart():
    j = pipeline.Job("x.pdf", 10)
    pipeline.JOBS[j.id] = j
    j.status = "running"
    j.phase = "Running OCR"
    j.persist()  # what the disk holds when the process dies mid-job
    d = pipeline.get_job(j.id)
    assert d["status"] == "running"  # still in memory
    pipeline.JOBS.pop(j.id, None)  # process restarted: memory is gone
    d = pipeline.get_job(j.id)
    assert d["status"] == "failed" and d["error_code"] == "interrupted" and "restarted" in d["error"]
    assert "Traceback" not in json.dumps(d)


def test_pdf_tables_never_use_the_onnx_layout_model():
    from app.importers import pdf_importer
    import inspect
    import pymupdf.table as t
    if "use_layout" in inspect.signature(t.find_tables).parameters:
        assert pdf_importer._FIND_TABLES_KW == {"use_layout": False}
