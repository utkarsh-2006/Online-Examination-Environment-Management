"""Content review gate: content that may be corrupted can never reach a student paper unnoticed.

An equation flagged as unreadable (or an equation-editor formula / a lost symbol) blocks generation of any
examination that includes its question, until the teacher records a decision for that question:
- "corrected": they fixed it (re-checked: the unreadable glyphs must be gone), or
- "override": they explicitly publish it exactly as extracted.
The generic "extraction warnings reviewed" tick does not clear it, an edited draft cannot drop the finding, and the
API refuses generation with 409. Real-paper checks skip when the PDFs are absent (they are not committed).

Run:  .venv\\Scripts\\python.exe -m pytest -q tests\\test_content_review_gate.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PDFS = Path(os.environ.get("EXAM_VALIDATION_PDFS", ROOT / "logs" / "validation" / "pdfs"))
os.environ.setdefault("EXAMFORGE_DATA", tempfile.mkdtemp(prefix="examforge-test-"))
sys.path.insert(0, str(ROOT / "backend"))

import pymupdf as fitz  # noqa: E402
from fastapi import HTTPException  # noqa: E402

from app import generator, main, pipeline, storage  # noqa: E402
from app.richtext import to_plain  # noqa: E402
from app.schema import Exam, Question, Section  # noqa: E402
from app.storage import load_exam  # noqa: E402
from app.validation import blocking_questions, validate_exam  # noqa: E402

GARBLED = "Design a FIR filter: |Hd(e jω)|=e− j 2ω∨ω∨≤0.25 π ¿00.25 π<¿ω∨≤π"
FIXED = "Design a FIR filter: H<sub>d</sub>(e<sup>jω</sup>) = e<sup>−j2ω</sup> for |ω| ≤ 0.25π, and 0 for 0.25π &lt; |ω| ≤ π"
FLAG = {"code": "equation_unreadable", "severity": "warning", "message": "An equation in this question did not come through the PDF text layer cleanly."}


def make_exam() -> Exam:
    a, b = Section(title="Part A"), Section(title="Part B")
    ex = Exam(title="Gate test", sections=[a, b], questions=[
        Question(number="1", type="short_answer", text="What is the DFT?", marks=2, section_id=a.id),
        Question(number="2", type="long_answer", text=GARBLED, marks=14, section_id=b.id,
                 metadata={"extraction_issues": [dict(FLAG)]}),
    ])
    validate_exam(ex)
    return ex


def q2(ex):
    return next(q for q in ex.questions if q.number == "2")


# ---------------------------------------------------------------- the gate itself
def test_flagged_equation_blocks_generation():
    ex = make_exam()
    issue = next(i for i in q2(ex).validation.issues if i.code == "equation_unreadable")
    assert issue.blocking and issue.severity == "warning"
    assert q2(ex).validation.status == "needs_review"
    with pytest.raises(generator.ReviewRequiredError) as e:
        generator.generate(ex)
    assert e.value.numbers == ["2"]
    assert "Publish as extracted" in str(e.value)


def test_generic_reviewed_tick_does_not_clear_it():
    ex = make_exam()
    q2(ex).metadata["reviewed"] = True
    validate_exam(ex)
    assert blocking_questions(ex) == [q2(ex)]
    with pytest.raises(generator.ReviewRequiredError):
        generator.generate(ex)


def test_claiming_corrected_without_fixing_still_blocks():
    ex = make_exam()
    q2(ex).metadata["content_review"] = {"status": "corrected"}
    validate_exam(ex)
    issue = next(i for i in q2(ex).validation.issues if i.code == "equation_unreadable")
    assert issue.blocking and "still contains unreadable" in issue.message
    with pytest.raises(generator.ReviewRequiredError):
        generator.generate(ex)


def test_corrected_equation_unblocks():
    ex = make_exam()
    q2(ex).text = FIXED
    q2(ex).metadata["content_review"] = {"status": "corrected"}
    validate_exam(ex)
    assert not blocking_questions(ex)
    assert [i.severity for i in q2(ex).validation.issues if i.code == "equation_unreadable"] == ["info"]
    paper = generator.generate(ex)
    assert len(paper["questions"]) == 2 and paper["total_marks"] == 16
    assert "∨" not in str(paper)


def test_explicit_override_publishes_as_extracted_and_says_so():
    ex = make_exam()
    q2(ex).metadata["content_review"] = {"status": "override"}
    validate_exam(ex)
    info = next(i for i in q2(ex).validation.issues if i.code == "equation_unreadable")
    assert not info.blocking and info.severity == "info" and "override" in info.message
    paper = generator.generate(ex)
    assert len(paper["questions"]) == 2


def test_unknown_decision_is_not_a_decision():
    ex = make_exam()
    q2(ex).metadata["content_review"] = {"status": "looks fine"}
    validate_exam(ex)
    assert blocking_questions(ex)


def test_gate_is_recomputed_not_taken_from_a_stale_status():
    # a stored validation result cannot unlock generation: generate() re-derives the gate from the content
    ex = make_exam()
    q2(ex).validation.issues = []
    q2(ex).validation.status = "ok"
    with pytest.raises(generator.ReviewRequiredError):
        generator.generate(ex)


def test_random_selection_cannot_slip_past_the_gate():
    ex = make_exam()
    ex.settings.question_limit = 1
    ex.settings.shuffle_questions = True
    for _ in range(5):
        with pytest.raises(generator.ReviewRequiredError):
            generator.generate(ex)


def test_leaving_the_section_out_is_allowed():
    ex = make_exam()
    ex.settings.included_sections = [ex.sections[0].id]
    paper = generator.generate(ex)
    assert [q["number"] for q in paper["questions"]] == ["1"]


def test_lost_symbol_and_equation_check_also_gate():
    for code in ("symbol_lost", "equation_check"):
        ex = make_exam()
        q2(ex).text = FIXED
        q2(ex).metadata["extraction_issues"] = [{"code": code, "severity": "warning", "message": "check it"}]
        validate_exam(ex)
        assert blocking_questions(ex) == [q2(ex)], code
        q2(ex).metadata["content_review"] = {"status": "corrected"}
        validate_exam(ex)
        assert not blocking_questions(ex), code


# ---------------------------------------------------------------- through the API
def test_api_refuses_generation_with_409_and_keeps_the_finding():
    ex = make_exam()
    storage.save_exam(ex)
    with pytest.raises(HTTPException) as e:
        main.generate(ex.id)
    assert e.value.status_code == 409 and "question(s) 2" in e.value.detail

    # an edited draft that drops the finding does not bypass the gate
    edited = ex.model_copy(deep=True)
    q2(edited).metadata["extraction_issues"] = []
    main.put_exam(ex.id, edited)
    assert blocking_questions(load_exam(ex.id))
    with pytest.raises(HTTPException):
        main.generate(ex.id)

    # an explicit decision is stored with the server's timestamp, and then generation works
    decided = load_exam(ex.id)
    q2(decided).metadata["content_review"] = {"status": "override", "at": "1999-01-01"}
    main.put_exam(ex.id, decided)
    saved = q2(load_exam(ex.id)).metadata["content_review"]
    assert saved["status"] == "override" and saved["by"] == "teacher" and not saved["at"].startswith("1999")
    paper = main.generate(ex.id)
    assert len(paper["questions"]) == 2


# ---------------------------------------------------------------- drawn overbars (X̄, X̿)
def overbar_pdf() -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((50, 60), "PART- A (2 x 2 = 4 Marks)", fontsize=12)
    page.insert_text((50, 100), "1. The sample mean", fontsize=12)
    x = 50 + fitz.get_text_length("1. The sample mean ", fontname="helv", fontsize=12)
    page.insert_text((x, 100), "X", fontsize=12, fontname="Times-Italic")
    w = fitz.get_text_length("X", fontname="Times-Italic", fontsize=12)
    page.draw_rect(fitz.Rect(x + 0.3, 90.2, x + w - 0.3, 90.6), color=None, fill=(0, 0, 0))  # bar on the glyph's top
    page.insert_text((x + w + 2, 100), "= 99.6 is given. Find the limits.", fontsize=12)
    page.insert_text((50, 140), "2. Find the median of the data below.", fontsize=12)
    page.draw_line((50, 160), (400, 160))  # a long rule: never an overbar
    return doc.tobytes()


def test_drawn_overbar_becomes_a_combining_overline():
    job = pipeline.submit("overbar.pdf", overbar_pdf())
    t0 = time.time()
    while job.status in ("queued", "running"):
        time.sleep(0.05)
        assert time.time() - t0 < 60
    assert job.status == "done", job.error
    ex = load_exam(job.exam_id)
    q1 = next(q for q in ex.questions if q.number == "1")
    assert "X\u0305" in to_plain(q1.text), q1.text
    q2_ = next(q for q in ex.questions if q.number == "2")
    assert "\u0305" not in to_plain(q2_.text)


# ---------------------------------------------------------------- the real papers
def _run(name):
    path = PDFS / name
    if not path.exists():
        pytest.skip(f"{name} is not in {PDFS}")
    job = pipeline.submit(name, path.read_bytes())
    t0 = time.time()
    while job.status in ("queued", "running"):
        time.sleep(0.05)
        assert time.time() - t0 < 120
    assert job.status == "done", job.error
    return load_exam(job.exam_id)


def test_ec18502_garbled_equations_cannot_be_published_unreviewed():
    ex = _run("EC18502.pdf")
    with pytest.raises(generator.ReviewRequiredError) as e:
        generator.generate(ex)
    assert e.value.numbers == ["12", "13", "14"]
    # Q12's fallback glyphs: "corrected" without editing is refused; an explicit override is accepted
    q12 = next(q for q in ex.questions if q.number == "12")
    for q in ex.questions:
        if q.number in ("13", "14"):
            q.metadata["content_review"] = {"status": "corrected"}
    q12.metadata["content_review"] = {"status": "corrected"}
    validate_exam(ex)
    assert [q.number for q in blocking_questions(ex)] == ["12"]
    q12.metadata["content_review"] = {"status": "override"}
    validate_exam(ex)
    assert generator.generate(ex)["total_marks"] == 100


def test_om22001_q18_bars_recovered_and_still_checked():
    ex = _run("OM22001-25211048.pdf")
    q18 = next(q for q in ex.questions if q.number == "18")
    text = to_plain(q18.text)
    # printed: "averages (X̄) and ranges (R) … results: X̿=99.6, R̄=7.0"
    assert "X\u0305" in text and "X\u033f=99.6" in text.replace(" ", "") and "R\u0305=7.0" in text.replace(" ", "")
    assert "(R)" in text  # the plain "(R)" has no bar
    assert q18.metadata.get("overbars_recovered") is True
    with pytest.raises(generator.ReviewRequiredError) as e:
        generator.generate(ex)
    assert e.value.numbers == ["18"]
